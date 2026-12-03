package main

import (
	"cmp"
	"math"
	"slices"

	ext "k8s.io/kube-scheduler/extender/v1"
)

const (
	podMargin  = 128
	nodeMargin = 256
	tpotLimit  = 100
)

type placement struct {
	workload
	err  error
	vram int
}

type candidate struct {
	gpuNode
	pods      []placement
	gpuSlots  int64
	usedSlots int64
	ready     bool
}

func (c candidate) fitsSlots(request int64) bool {
	return request == 0 || (c.ready && c.usedSlots+request <= c.gpuSlots)
}

func predictedVRAM(p profiles, c candidate, incoming workload) (int, error) {
	total, err := p.vram(incoming.model, c.gpu, incoming.context)
	if err != nil {
		return 0, err
	}
	for _, pod := range c.pods {
		if pod.err != nil {
			return 0, pod.err
		}
		vram := pod.vram
		var err error
		if vram == 0 {
			vram, err = p.vram(pod.model, c.gpu, pod.context)
		}
		if err != nil {
			return 0, err
		}
		total += vram
	}
	return total, nil
}

type rank struct {
	host string
	// stranded counts waiting P2 Pods that no node could hold after this placement.
	stranded int
	// overloads counts Pods whose planned rate exceeds their profiled capacity.
	overloads   int
	violations  int
	load        float64
	loss        float64
	utilization float64
}

func compareRanks(a, b rank) int {
	if result := cmp.Compare(a.stranded, b.stranded); result != 0 {
		return result
	}
	if result := cmp.Compare(a.overloads, b.overloads); result != 0 {
		return result
	}
	if result := cmp.Compare(a.violations, b.violations); result != 0 {
		return result
	}
	if result := cmp.Compare(a.load, b.load); result != 0 {
		return result
	}
	if result := cmp.Compare(a.loss, b.loss); result != 0 {
		return result
	}
	return cmp.Compare(a.utilization, b.utilization)
}

func scoreRanks(ranks []rank) ext.HostPriorityList {
	slices.SortStableFunc(ranks, compareRanks)
	result := make(ext.HostPriorityList, 0, len(ranks))
	score := int64(10)
	for i, current := range ranks {
		if i > 0 && compareRanks(ranks[i-1], current) != 0 {
			score = max(0, score-5)
		}
		result = append(result, ext.HostPriority{Host: current.host, Score: score})
	}
	return result
}

func rankCandidate(p profiles, c candidate, incoming workload, speed func(string, string, []string) (performance, error)) (rank, error) {
	total, err := predictedVRAM(p, c, incoming)
	if err != nil {
		return rank{}, err
	}
	r := rank{utilization: float64(total) / float64(c.memory)}
	pods := slices.Clone(c.pods)
	// Keep floating-point accumulation deterministic across equivalent ledgers.
	slices.SortStableFunc(pods, func(a, b placement) int { return cmp.Compare(a.model, b.model) })
	models := make([]string, 0, len(pods))
	for _, pod := range pods {
		models = append(models, pod.model)
	}
	newPerformance, err := speed(incoming.model, c.gpu, models)
	if err != nil {
		return rank{}, err
	}
	newBaseline, err := speed(incoming.model, "rtx3070", nil)
	if err != nil {
		return rank{}, err
	}
	r.loss = 1 - newPerformance.tps/newBaseline.tps
	if newPerformance.tpot > tpotLimit {
		r.violations++
	}
	r.addLoad(incoming.rate, newPerformance.cap)
	for i, model := range models {
		others := append(slices.Clone(models[:i]), models[i+1:]...)
		after, err := speed(model, c.gpu, append(others, incoming.model))
		if err != nil {
			return rank{}, err
		}
		if after.tpot > tpotLimit {
			r.violations++
		}
		r.addLoad(pods[i].rate, after.cap)
		baseline, err := speed(model, "rtx3070", nil)
		if err != nil {
			return rank{}, err
		}
		before, err := speed(model, c.gpu, others)
		if err != nil {
			return rank{}, err
		}
		r.loss += (before.tps - after.tps) / baseline.tps
	}
	return r, nil
}

// addLoad records the utilization of one Pod. Without a measured capacity the Pod
// adds no load term, which keeps the earlier ranking for profiles without cap_rps.
func (r *rank) addLoad(rate, capacity float64) {
	if rate <= 0 || capacity <= 0 || math.IsInf(capacity, 1) {
		return
	}
	utilization := rate / capacity
	if utilization > 1 {
		r.overloads++
	}
	r.load = max(r.load, utilization)
}

// strandedAfter places the incoming Pod on host and then the waiting Pods by
// best-fit decreasing VRAM over all nodes. It returns how many waiting Pods fit nowhere.
// The check uses the same VRAM, margin and GPU slot rules as Filter.
func strandedAfter(p profiles, nodes map[string]candidate, host string, incoming workload, waiting []workload) int {
	type state struct {
		candidate
		used int
	}
	states := make(map[string]*state, len(nodes))
	names := make([]string, 0, len(nodes))
	for name, c := range nodes {
		used := 0
		for _, pod := range c.pods {
			vram := pod.vram
			if vram == 0 {
				vram, _ = p.vram(pod.model, c.gpu, pod.context)
			}
			used += vram + podMargin
		}
		states[name] = &state{c, used}
		names = append(names, name)
	}
	slices.Sort(names)
	place := func(name string, work workload) bool {
		st := states[name]
		vram, err := p.vram(work.model, st.gpu, work.context)
		if err != nil || !st.fitsSlots(1) || st.used+vram+podMargin > st.memory-nodeMargin {
			return false
		}
		st.used += vram + podMargin
		st.usedSlots++
		return true
	}
	if _, ok := states[host]; !ok || !place(host, incoming) {
		return len(waiting) + 1
	}
	// Largest first; the 3070 reference size orders models of every context alike.
	order := slices.Clone(waiting)
	size := func(w workload) int {
		v, _ := p.vram(w.model, "rtx3070", w.context)
		return v
	}
	slices.SortStableFunc(order, func(a, b workload) int { return cmp.Compare(size(b), size(a)) })
	stranded := 0
	for _, work := range order {
		best, bestFree := "", 0
		for _, name := range names {
			st := states[name]
			vram, err := p.vram(work.model, st.gpu, work.context)
			if err != nil || !st.fitsSlots(1) {
				continue
			}
			free := st.memory - nodeMargin - st.used - vram - podMargin
			if free >= 0 && (best == "" || free < bestFree) {
				best, bestFree = name, free
			}
		}
		if best == "" || !place(best, work) {
			stranded++
		}
	}
	return stranded
}
