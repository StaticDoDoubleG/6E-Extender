package main

import (
	"cmp"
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
	host        string
	violations  int
	loss        float64
	utilization float64
}

func compareRanks(a, b rank) int {
	if result := cmp.Compare(a.violations, b.violations); result != 0 {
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
	models := make([]string, 0, len(c.pods))
	for _, pod := range c.pods {
		models = append(models, pod.model)
	}
	// Keep floating-point accumulation deterministic across equivalent ledgers.
	slices.Sort(models)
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
	for i, model := range models {
		others := append(slices.Clone(models[:i]), models[i+1:]...)
		after, err := speed(model, c.gpu, append(others, incoming.model))
		if err != nil {
			return rank{}, err
		}
		if after.tpot > tpotLimit {
			r.violations++
		}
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
