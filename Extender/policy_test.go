package main

import (
	"context"
	"slices"
	"testing"
	"time"

	v1 "k8s.io/api/core/v1"
	ext "k8s.io/kube-scheduler/extender/v1"
)

func TestUnknownTerminationKeepsDurableAllocation(t *testing.T) {
	for _, reason := range []string{"ContainerStatusUnknown", "Unknown"} {
		t.Run(reason, func(t *testing.T) {
			s, pod := recoveryFixture(t, "8192")
			entry := pendingEntry(s, pod)
			entry.State, entry.GPUSlots = confirmed, 1
			_ = s.saveLocked(entry, "test", "existing allocation")
			failed := pod.DeepCopy()
			failed.Spec.NodeName, failed.Status.Phase = "fast", v1.PodFailed
			failed.Status.ContainerStatuses = []v1.ContainerStatus{{Name: "llama", State: v1.ContainerState{
				Terminated: &v1.ContainerStateTerminated{ExitCode: 137, Reason: reason},
			}}}
			s.observePod(failed)
			s.deletePod(failed)
			rows, err := s.store.load()
			if err != nil || len(rows) != 1 || rows[0].State != needsReview || rows[0].VRAM != 2244 || rows[0].GPUSlots != 1 {
				t.Fatalf("uncertain termination freed allocation: %+v %v", rows, err)
			}
			// A real runtime termination report can still resolve the entry.
			failed.Status.ContainerStatuses[0].State.Terminated.Reason = "Error"
			s.observePod(failed)
			if s.ledger[pod.UID].State != released {
				t.Fatal("positive termination report did not release allocation")
			}
		})
	}
}

func TestP2MissingPerformanceIsRejectedBeforeScoringAndBind(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	p := *s.table.Load()
	rows := p[profileKey{"qwen2.5-3b", "rtx3070"}]
	for i := range rows {
		rows[i].TPOT = nil
	}
	p[profileKey{"qwen2.5-3b", "rtx3070"}] = rows
	names := []string{"fast", "other"}
	var wait time.Duration
	filtered := s.filter(context.Background(), ext.ExtenderArgs{Pod: pod, NodeNames: &names}, &wait)
	if filtered.Error != "" || filtered.NodeNames == nil || len(*filtered.NodeNames) != 0 || s.gate.released != nil {
		t.Fatalf("P2 allowed unscorable candidates: %+v", filtered)
	}
	if s.rejections["performance_profile"] != 2 {
		t.Fatal("missing performance rejection was not counted")
	}
	s.bindPod = func(context.Context, *v1.Binding) error { t.Fatal("unscorable P2 Bind sent"); return nil }
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error == "" || len(s.ledger) != 0 {
		t.Fatal("Bind did not recheck P2 performance")
	}
	// P1 needs VRAM only, so incomplete performance must not disable it.
	p1 := pod.DeepCopy()
	p1.Spec.SchedulerName = "sched-p1"
	filtered = s.filter(context.Background(), ext.ExtenderArgs{Pod: p1, NodeNames: &names}, &wait)
	if filtered.NodeNames == nil || !slices.Equal(*filtered.NodeNames, names) {
		t.Fatalf("P1 incorrectly requires performance: %+v", filtered)
	}
	s.gate.release(pod.UID)
}

func TestP2FilterChecksPerformanceOfExistingPods(t *testing.T) {
	s, incoming := recoveryFixture(t, "8192")
	old := pendingEntry(s, incoming)
	old.UID, old.Name, old.State = "old", "old", confirmed
	_ = s.saveLocked(old, "test", "existing 3B pod")
	incoming.Spec.Containers[0].Args = []string{"-m", "/models/qwen2.5-0.5b-instruct-q4_k_m.gguf"}
	p := *s.table.Load()
	rows := p[profileKey{"qwen2.5-3b", "rtx3070"}]
	for i := range rows {
		if len(rows[i].Corunners) == 1 {
			rows[i].TPOT = nil
		}
	}
	p[profileKey{"qwen2.5-3b", "rtx3070"}] = rows
	tps, tpot := 300.0, 10.0
	key := profileKey{"qwen2.5-0.5b", "rtx3070"}
	p[key] = append(p[key], profileRow{Model: key.model, GPU: key.gpu, Context: 4096, VRAM: 700,
		Corunners: []string{"qwen2.5-3b"}, TPS: &tps, TPOT: &tpot})
	var wait time.Duration
	names := []string{"fast"}
	result := s.filter(context.Background(), ext.ExtenderArgs{Pod: incoming, NodeNames: &names}, &wait)
	if result.NodeNames == nil || len(*result.NodeNames) != 0 {
		t.Fatalf("ignored existing pod's missing co-location profile: %+v", result)
	}
}

func TestReservationWaitsWhenOriginalNodeIsNotInSchedulerCandidates(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_ = s.saveLocked(pendingEntry(s, pod), "test", "pending reservation")
	var wait time.Duration
	names := []string{"other"} // Native scheduler excluded fast (e.g. affinity or CPU).
	result := s.filter(context.Background(), ext.ExtenderArgs{Pod: pod, NodeNames: &names}, &wait)
	if result.NodeNames == nil || len(*result.NodeNames) != 0 || s.ledger[pod.UID].State != reserved {
		t.Fatalf("moved or lost reservation: %+v", result)
	}
	names = []string{"fast", "other"}
	result = s.filter(context.Background(), ext.ExtenderArgs{Pod: pod, NodeNames: &names}, &wait)
	if result.NodeNames == nil || !slices.Equal(*result.NodeNames, []string{"fast"}) {
		t.Fatalf("original node did not recover: %+v", result)
	}
	s.gate.release(pod.UID)
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error != "" || s.activeCountLocked() != 1 {
		t.Fatalf("scheduler retry did not reuse reservation: %+v", result)
	}
}
