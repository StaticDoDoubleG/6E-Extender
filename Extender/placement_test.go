package main

import (
	"os"
	"slices"
	"testing"
)

func publishedProfiles(t *testing.T) profiles {
	t.Helper()
	data, err := os.ReadFile("../data/profiles/profile.json")
	if os.IsNotExist(err) {
		t.Skip("published profile is absent from this checkout")
	}
	if err != nil {
		t.Fatal(err)
	}
	p, err := parseProfiles(data)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func fixedSpeed(p profiles) func(string, string, []string) (performance, error) {
	return func(model, gpu string, peers []string) (performance, error) {
		value, _, err := p.speed(model, gpu, peers)
		return value, err
	}
}

// replayP2 places Pods one at a time the way kube-scheduler does with only the
// P2 extender scoring: Filter by VRAM and slots, then the best rank wins.
func replayP2(t *testing.T, p profiles, order []workload) (map[string][]workload, int) {
	t.Helper()
	nodes := map[string]candidate{
		"gpu-3070":   {gpuNode: gpuNode{"rtx3070", 8192}, gpuSlots: 4, ready: true},
		"gpu-3050":   {gpuNode: gpuNode{"rtx3050-6g", 6144}, gpuSlots: 4, ready: true},
		"gpu-1050ti": {gpuNode: gpuNode{"gtx1050ti", 4096}, gpuSlots: 4, ready: true},
	}
	names := []string{"gpu-1050ti", "gpu-3050", "gpu-3070"}
	placed := make(map[string][]workload)
	pending := 0
	for i, work := range order {
		waiting := slices.Clone(order[i+1:])
		var ranks []rank
		for _, name := range names {
			c := nodes[name]
			total, err := predictedVRAM(p, c, work)
			if err != nil || !c.fitsSlots(1) || total+(len(c.pods)+1)*podMargin > c.memory-nodeMargin {
				continue
			}
			r, err := rankCandidate(p, c, work, fixedSpeed(p))
			if err != nil {
				t.Fatal(err)
			}
			r.host = name
			r.future = lookahead(p, nodes, name, work, waiting)
			ranks = append(ranks, r)
		}
		if len(ranks) == 0 {
			pending++
			continue
		}
		best := scoreRanks(ranks)[0].Host
		c := nodes[best]
		vram, _ := p.vram(work.model, c.gpu, work.context)
		c.pods = append(c.pods, placement{workload: work, vram: vram})
		c.usedSlots++
		nodes[best] = c
		placed[best] = append(placed[best], work)
	}
	return placed, pending
}

// S5 seed 2 order from data/results/s5-matrix-02 (run s5-f39871b0...). The earlier
// ranking put a 0.5B Pod on the 1050 Ti, leaving a 3B Pod 58 MiB short everywhere.
func TestS5Seed2OrderPlacesEveryPod(t *testing.T) {
	p := publishedProfiles(t)
	small := workload{model: "qwen2.5-0.5b", context: 4096}
	mid := workload{model: "qwen2.5-1.5b", context: 4096}
	large := workload{model: "qwen2.5-3b", context: 32768}
	order := []workload{mid, small, small, small, large, large, large, mid}
	placed, pending := replayP2(t, p, order)
	if pending != 0 {
		t.Fatalf("P2 left %d Pods pending: %v", pending, placed)
	}
}

func TestLookaheadCountsWaitingPodsThatFitNowhere(t *testing.T) {
	p := publishedProfiles(t)
	nodes := map[string]candidate{
		"small": {gpuNode: gpuNode{"gtx1050ti", 4096}, gpuSlots: 4, ready: true},
	}
	large := workload{model: "qwen2.5-3b", context: 32768}
	small := workload{model: "qwen2.5-0.5b", context: 4096}
	if got := lookahead(p, nodes, "small", small, []workload{large}).stranded; got != 1 {
		t.Fatalf("a 0.5B Pod on an empty 1050 Ti should strand the waiting 3B Pod, got %d", got)
	}
	if got := lookahead(p, nodes, "small", large, nil).stranded; got != 0 {
		t.Fatalf("a lone 3B Pod fits the 1050 Ti, got %d", got)
	}
}

func TestLoadRanksOverloadBeforeSpeed(t *testing.T) {
	capacity := 1.0
	tps, tpot := 100.0, 10.0
	p := profiles{
		{"qwen2.5-0.5b", "rtx3070"}: {{Model: "qwen2.5-0.5b", GPU: "rtx3070", Context: 4096, VRAM: 600,
			Corunners: []string{}, TPS: &tps, TPOT: &tpot, CapRPS: &capacity}},
	}
	busy := candidate{gpuNode: gpuNode{"rtx3070", 8192}, gpuSlots: 4, ready: true,
		pods: []placement{{workload: workload{model: "qwen2.5-0.5b", context: 4096, rate: 0.9}, vram: 600}}}
	idle := candidate{gpuNode: gpuNode{"rtx3070", 8192}, gpuSlots: 4, ready: true}
	speed := func(model, gpu string, peers []string) (performance, error) {
		// Sharing halves the capacity of every Pod on the GPU.
		return performance{tps, tpot, capacity / float64(len(peers)+1)}, nil
	}
	work := workload{model: "qwen2.5-0.5b", context: 4096, rate: 0.4}
	onBusy, err := rankCandidate(p, busy, work, speed)
	if err != nil {
		t.Fatal(err)
	}
	onIdle, err := rankCandidate(p, idle, work, speed)
	if err != nil {
		t.Fatal(err)
	}
	if onBusy.overloads != 1 || onIdle.overloads != 0 || compareRanks(onIdle, onBusy) >= 0 {
		t.Fatalf("overloaded placement was not ranked last: busy %+v idle %+v", onBusy, onIdle)
	}
	// Without measured capacity the load terms stay empty.
	none := func(model, gpu string, peers []string) (performance, error) { return performance{tps, tpot, 0}, nil }
	if r, _ := rankCandidate(p, busy, work, none); r.overloads != 0 || r.load != 0 {
		t.Fatalf("load counted without capacity: %+v", r)
	}
}

// finalLoad evaluates every placed Pod against the capacity of its final co-runner set.
func finalLoad(t *testing.T, p profiles, placed map[string][]workload) (int, float64) {
	t.Helper()
	gpus := map[string]string{"gpu-3070": "rtx3070", "gpu-3050": "rtx3050-6g", "gpu-1050ti": "gtx1050ti"}
	overloads, load := 0, 0.0
	for node, pods := range placed {
		for i, work := range pods {
			var peers []string
			for j, other := range pods {
				if j != i {
					peers = append(peers, other.model)
				}
			}
			slices.Sort(peers)
			value, _, err := p.speed(work.model, gpus[node], peers)
			if err != nil {
				t.Fatal(err)
			}
			utilization := work.rate / value.cap
			if utilization > 1 {
				overloads++
			}
			load = max(load, utilization)
		}
	}
	return overloads, load
}

// Scheduling orders and request rates of the five P2 runs in data/results/s5-matrix-04.
// The harness rates give every Pod utilization 0.6 in some feasible placement; the
// earlier greedy ranking overloaded a 3050 or 1050 Ti Pod in seeds 1, 3, 4 and 5.
func TestS5Matrix04OrdersAvoidOverload(t *testing.T) {
	p := publishedProfiles(t)
	type pod struct {
		model   string
		context int
		rate    float64
	}
	seeds := map[int][]pod{
		1: {{"qwen2.5-0.5b", 4096, 0.3484}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-3b", 32768, 0.3463}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-3b", 32768, 0.2149}, {"qwen2.5-3b", 32768, 0.1416}, {"qwen2.5-1.5b", 4096, 0.3463}, {"qwen2.5-1.5b", 4096, 0.3463}},
		2: {{"qwen2.5-1.5b", 4096, 0.3463}, {"qwen2.5-0.5b", 4096, 0.3484}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-3b", 32768, 0.3463}, {"qwen2.5-3b", 32768, 0.2149}, {"qwen2.5-3b", 32768, 0.1416}, {"qwen2.5-1.5b", 4096, 0.3463}},
		3: {{"qwen2.5-0.5b", 4096, 0.3484}, {"qwen2.5-3b", 32768, 0.3463}, {"qwen2.5-3b", 32768, 0.2149}, {"qwen2.5-1.5b", 4096, 0.3463}, {"qwen2.5-3b", 32768, 0.1416}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-1.5b", 4096, 0.3463}},
		4: {{"qwen2.5-3b", 32768, 0.3463}, {"qwen2.5-1.5b", 4096, 0.3463}, {"qwen2.5-3b", 32768, 0.2149}, {"qwen2.5-1.5b", 4096, 0.3463}, {"qwen2.5-3b", 32768, 0.1416}, {"qwen2.5-0.5b", 4096, 0.3484}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-0.5b", 4096, 0.2540}},
		5: {{"qwen2.5-0.5b", 4096, 0.3484}, {"qwen2.5-3b", 32768, 0.3463}, {"qwen2.5-3b", 32768, 0.2149}, {"qwen2.5-3b", 32768, 0.1416}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-1.5b", 4096, 0.3463}, {"qwen2.5-0.5b", 4096, 0.2540}, {"qwen2.5-1.5b", 4096, 0.3463}},
	}
	for seed, pods := range seeds {
		order := make([]workload, 0, len(pods))
		for _, x := range pods {
			order = append(order, workload{model: x.model, context: x.context, rate: x.rate})
		}
		placed, pending := replayP2(t, p, order)
		overloads, load := finalLoad(t, p, placed)
		t.Logf("seed %d: pending %d overloads %d max utilization %.2f", seed, pending, overloads, load)
		if pending != 0 || overloads != 0 {
			t.Errorf("seed %d: pending %d overloads %d placement %v", seed, pending, overloads, placed)
		}
	}
}
