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
	// future is the best completion with the waiting P2 Pods after this placement.
	future outlook
	// overloads counts Pods whose planned rate exceeds their profiled capacity.
	overloads   int
	violations  int
	load        float64
	loss        float64
	utilization float64
}

func compareRanks(a, b rank) int {
	if result := compareOutlooks(a.future, b.future); result != 0 {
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

// maxLookahead bounds the exhaustive completion search. Waiting Pods beyond it
// (sorted by UID) are left out of the lookahead.
const maxLookahead = 8

// outlook is the best completion of the cluster after one placement choice.
type outlook struct {
	// stranded counts waiting P2 Pods that no node could hold.
	stranded int
	// overloads and load cover every Pod on every node in that completion.
	overloads int
	load      float64
}

func compareOutlooks(a, b outlook) int {
	if result := cmp.Compare(a.stranded, b.stranded); result != 0 {
		return result
	}
	if result := cmp.Compare(a.overloads, b.overloads); result != 0 {
		return result
	}
	return cmp.Compare(a.load, b.load)
}

// lookahead places the incoming Pod on host and then searches every assignment of
// the waiting Pods to nodes (or to no node). It returns the best completion by
// stranded Pods, then overloaded Pods, then the highest utilization. VRAM, margin
// and GPU slot rules are the same as Filter. Capacity uses the profile for each
// node's final co-runner set; a Pod without rate or capacity adds no load.
func lookahead(p profiles, nodes map[string]candidate, host string, incoming workload, waiting []workload) outlook {
	type state struct {
		candidate
		used int
		work []workload
	}
	names := make([]string, 0, len(nodes))
	for name := range nodes {
		names = append(names, name)
	}
	slices.Sort(names)
	states := make([]*state, len(names))
	hostIndex := -1
	for i, name := range names {
		c := nodes[name]
		st := &state{candidate: c}
		for _, pod := range c.pods {
			vram := pod.vram
			if vram == 0 {
				vram, _ = p.vram(pod.model, c.gpu, pod.context)
			}
			st.used += vram + podMargin
			st.work = append(st.work, pod.workload)
		}
		states[i] = st
		if name == host {
			hostIndex = i
		}
	}
	if len(waiting) > maxLookahead {
		waiting = waiting[:maxLookahead]
	}
	worst := outlook{stranded: len(waiting) + 1}
	place := func(st *state, work workload) (int, bool) {
		vram, err := p.vram(work.model, st.gpu, work.context)
		if err != nil || !st.fitsSlots(1) || st.used+vram+podMargin > st.memory-nodeMargin {
			return 0, false
		}
		st.used += vram + podMargin
		st.usedSlots++
		st.work = append(st.work, work)
		return vram, true
	}
	unplace := func(st *state, vram int) {
		st.used -= vram + podMargin
		st.usedSlots--
		st.work = st.work[:len(st.work)-1]
	}
	if hostIndex < 0 {
		return worst
	}
	vram, ok := place(states[hostIndex], incoming)
	if !ok {
		return worst
	}
	defer unplace(states[hostIndex], vram)
	evaluate := func(stranded int) outlook {
		result := outlook{stranded: stranded}
		for _, st := range states {
			for i, work := range st.work {
				if work.rate <= 0 {
					continue
				}
				peers := make([]string, 0, len(st.work)-1)
				for j, other := range st.work {
					if j != i {
						peers = append(peers, other.model)
					}
				}
				slices.Sort(peers)
				value, _, err := p.speed(work.model, st.gpu, peers)
				if err != nil || value.cap <= 0 || math.IsInf(value.cap, 1) {
					continue
				}
				utilization := work.rate / value.cap
				if utilization > 1 {
					result.overloads++
				}
				result.load = max(result.load, utilization)
			}
		}
		return result
	}
	best := worst
	var search func(i, stranded int)
	search = func(i, stranded int) {
		if stranded > best.stranded {
			return
		}
		if i == len(waiting) {
			if current := evaluate(stranded); compareOutlooks(current, best) < 0 {
				best = current
			}
			return
		}
		for _, st := range states {
			if vram, ok := place(st, waiting[i]); ok {
				search(i+1, stranded)
				unplace(st, vram)
			}
		}
		search(i+1, stranded+1)
	}
	search(0, 0)
	return best
}
