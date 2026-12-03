package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"sync"
	"sync/atomic"
	"time"

	v1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/tools/cache"
	ext "k8s.io/kube-scheduler/extender/v1"
)

type timing struct {
	requests   uint64
	processing time.Duration
	wait       time.Duration
	buckets    [10]uint64
}

var processingBounds = [10]time.Duration{
	time.Millisecond, 5 * time.Millisecond, 10 * time.Millisecond, 25 * time.Millisecond,
	50 * time.Millisecond, 75 * time.Millisecond, 100 * time.Millisecond,
	250 * time.Millisecond, time.Second, 5 * time.Second,
}

type server struct {
	gate             gate
	nodes, pods      cache.Store
	bindPod          func(context.Context, *v1.Binding) error
	table            atomic.Pointer[profiles]
	store            *ledgerStore
	getPod           func(context.Context, string, string) (*v1.Pod, error)
	namespace        string
	ready            atomic.Bool
	started          time.Time
	recoveryDuration atomic.Int64
	storageErrors    uint64
	failure          error
	inFlight         map[types.UID]bool
	recheck          map[types.UID]time.Time
	warned           map[types.UID]time.Time
	recheckEvery     time.Duration
	warnAfter        time.Duration

	mu                        sync.RWMutex
	ledger                    map[types.UID]ledgerEntry
	timings                   map[string]timing
	fallbacks, priorityErrors uint64
	rejections                map[string]uint64
}

func newServer(p profiles, nodes, pods cache.Store, bind func(context.Context, *v1.Binding) error) *server {
	s := &server{
		gate: gate{lease: 2 * time.Second}, nodes: nodes, pods: pods, bindPod: bind,
		ledger: make(map[types.UID]ledgerEntry), timings: make(map[string]timing), rejections: make(map[string]uint64),
	}
	s.inFlight = make(map[types.UID]bool)
	s.recheck = make(map[types.UID]time.Time)
	s.warned = make(map[types.UID]time.Time)
	s.recheckEvery = 30 * time.Second
	s.warnAfter = 60 * time.Second
	s.started = time.Now()
	s.table.Store(&p)
	return s
}

func managed(pod *v1.Pod) bool {
	return pod.Spec.SchedulerName == "sched-p1" || pod.Spec.SchedulerName == "sched-p2"
}

func terminated(pod *v1.Pod) bool {
	// Kubelet can synthesize a terminated state when CRI cannot locate a
	// container. It is not a positive runtime termination report.
	for _, status := range pod.Status.ContainerStatuses {
		if ended := status.State.Terminated; ended != nil &&
			(ended.Reason == "ContainerStatusUnknown" || ended.Reason == "Unknown") {
			return false
		}
	}
	switch pod.Status.Phase {
	case v1.PodSucceeded:
		return true
	case v1.PodFailed:
		// Node loss or eviction can mark the Pod failed without a runtime
		// termination report. Keep its allocation until termination is observed.
		for _, container := range pod.Spec.Containers {
			stopped := false
			for _, status := range pod.Status.ContainerStatuses {
				if status.Name == container.Name && status.State.Terminated != nil {
					stopped = true
					break
				}
			}
			if !stopped {
				return false
			}
		}
		return len(pod.Spec.Containers) != 0
	}
	return false
}

func (s *server) filter(ctx context.Context, args ext.ExtenderArgs, wait *time.Duration) ext.ExtenderFilterResult {
	if args.Pod == nil || args.Pod.UID == "" || args.NodeNames == nil {
		return ext.ExtenderFilterResult{Error: "pod UID and nodeNames are required"}
	}
	if !s.ready.Load() || (s.namespace != "" && args.Pod.Namespace != s.namespace) {
		return ext.ExtenderFilterResult{Error: "ledger unavailable or unexpected namespace"}
	}
	work, err := parsePod(args.Pod)
	if err != nil {
		return ext.ExtenderFilterResult{Error: err.Error()}
	}
	if work.model == "" {
		return ext.ExtenderFilterResult{NodeNames: args.NodeNames}
	}

	start := time.Now()
	err = s.gate.acquire(ctx, args.Pod.UID)
	*wait = time.Since(start)
	if err != nil {
		return ext.ExtenderFilterResult{Error: err.Error()}
	}
	p := *s.table.Load()
	var passed = make([]string, 0, len(*args.NodeNames))
	failed := make(ext.FailedNodesMap)
	candidates, existing := s.candidates(*args.NodeNames, args.Pod.UID)
	for _, name := range *args.NodeNames {
		if existing.UID != "" && (existing.State == needsReview || existing.Node != name) {
			failed[name] = "existing reservation restricts this UID to its original node, or requires review"
			continue
		}
		c, ok := candidates[name]
		if !ok {
			failed[name] = "GPU node metadata unavailable"
			s.reject("node_metadata")
			continue
		}
		if !c.fitsSlots(gpuRequest(args.Pod)) {
			failed[name] = "GPU node unavailable or slots occupied by confirmed placements or reservations"
			s.reject("gpu_slots")
			continue
		}
		total, err := predictedVRAM(p, c, work)
		if existing.UID != "" {
			fresh, freshErr := p.vram(work.model, c.gpu, work.context)
			if freshErr == nil {
				total += existing.VRAM - fresh
			}
		}
		if err != nil {
			failed[name] = err.Error()
			s.reject("profile")
			continue
		}
		needed := total + (len(c.pods)+1)*podMargin
		available := c.memory - nodeMargin
		if needed > available {
			failed[name] = fmt.Sprintf("requires %d MiB including existing pods and margins, GPU budget %d MiB", needed, available)
			s.reject("capacity")
			continue
		}
		if args.Pod.Spec.SchedulerName == "sched-p2" {
			if _, err := s.rankCandidate(p, c, work); err != nil {
				failed[name] = "performance profile unavailable: " + err.Error()
				s.reject("performance_profile")
				continue
			}
		}
		passed = append(passed, name)
	}
	if len(passed) == 0 {
		s.gate.release(args.Pod.UID)
	}
	return ext.ExtenderFilterResult{NodeNames: &passed, FailedNodes: failed}
}

func (s *server) reject(reason string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.rejections[reason]++
}

func (s *server) prioritize(args ext.ExtenderArgs) (ext.HostPriorityList, error) {
	if args.Pod == nil || args.NodeNames == nil {
		return nil, fmt.Errorf("pod and nodeNames are required")
	}
	work, err := parsePod(args.Pod)
	if err != nil {
		return nil, err
	}
	if work.model == "" {
		scores := make(ext.HostPriorityList, 0, len(*args.NodeNames))
		for _, name := range *args.NodeNames {
			scores = append(scores, ext.HostPriority{Host: name})
		}
		return scores, nil
	}
	candidates, _ := s.candidates(*args.NodeNames, args.Pod.UID)
	p := *s.table.Load()
	// The stranded check needs every GPU node, not only those Filter passed.
	everyNode, _ := s.candidates(s.nodes.ListKeys(), args.Pod.UID)
	waiting := s.pendingP2(args.Pod.UID)
	ranks := make([]rank, 0, len(*args.NodeNames))
	for _, name := range *args.NodeNames {
		c, ok := candidates[name]
		if !ok {
			return nil, fmt.Errorf("GPU node metadata unavailable for %s", name)
		}
		r, err := s.rankCandidate(p, c, work)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", name, err)
		}
		r.host = name
		r.stranded = strandedAfter(p, everyNode, name, work, waiting)
		ranks = append(ranks, r)
	}
	return scoreRanks(ranks), nil
}

// Filter and Prioritize must use the same complete performance calculation.
// A Prioritize error alone does not stop kube-scheduler from placing a pod.
func (s *server) rankCandidate(p profiles, c candidate, work workload) (rank, error) {
	return rankCandidate(p, c, work, func(model, gpu string, peers []string) (performance, error) {
		value, fallback, err := p.speed(model, gpu, peers)
		if fallback {
			s.mu.Lock()
			s.fallbacks++
			s.mu.Unlock()
		}
		return value, err
	})
}

func jsonResponse(w http.ResponseWriter, value any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(value)
}

func handle[T any](s *server, verb string, run func(http.ResponseWriter, *http.Request, T, *time.Duration)) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		var wait time.Duration
		defer func() {
			s.mu.Lock()
			defer s.mu.Unlock()
			t := s.timings[verb]
			t.requests++
			elapsed := time.Since(start) - wait
			t.processing += elapsed
			for i, bound := range processingBounds {
				if elapsed <= bound {
					t.buckets[i]++
				}
			}
			t.wait += wait
			s.timings[verb] = t
		}()
		if !s.ready.Load() {
			http.Error(w, "ledger recovery incomplete or storage unavailable", http.StatusServiceUnavailable)
			return
		}
		var args T
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<20)).Decode(&args); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		run(w, r, args, &wait)
	}
}

func (s *server) routes() http.Handler {
	mux := http.NewServeMux()
	filter := handle(s, "filter", func(w http.ResponseWriter, r *http.Request, args ext.ExtenderArgs, wait *time.Duration) {
		jsonResponse(w, s.filter(r.Context(), args, wait))
	})
	bind := handle(s, "bind", func(w http.ResponseWriter, r *http.Request, args ext.ExtenderBindingArgs, _ *time.Duration) {
		jsonResponse(w, s.bind(r.Context(), args))
	})
	for _, prefix := range []string{"/p1", "/p2"} {
		mux.HandleFunc("POST "+prefix+"/filter", filter)
		mux.HandleFunc("POST "+prefix+"/bind", bind)
	}
	mux.HandleFunc("POST /p2/prioritize", handle(s, "prioritize", func(w http.ResponseWriter, _ *http.Request, args ext.ExtenderArgs, _ *time.Duration) {
		result, err := s.prioritize(args)
		if err != nil {
			s.mu.Lock()
			s.priorityErrors++
			s.mu.Unlock()
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		jsonResponse(w, result)
	}))
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		if !s.ready.Load() {
			http.Error(w, "not ready", http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusOK)
	})
	mux.HandleFunc("GET /metrics", s.metrics)
	return mux
}

func (s *server) metrics(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	s.gate.mu.Lock()
	expired := s.gate.expired
	s.gate.mu.Unlock()
	s.mu.RLock()
	defer s.mu.RUnlock()
	fmt.Fprintln(w, "# TYPE extender_processing_seconds histogram")
	for verb, t := range s.timings {
		for i, bound := range processingBounds {
			fmt.Fprintf(w, "extender_processing_seconds_bucket{verb=%q,le=%q} %d\n", verb, fmt.Sprint(bound.Seconds()), t.buckets[i])
		}
		fmt.Fprintf(w, "extender_processing_seconds_bucket{verb=%q,le=\"+Inf\"} %d\n", verb, t.requests)
		fmt.Fprintf(w, "extender_processing_seconds_sum{verb=%q} %g\n", verb, t.processing.Seconds())
		fmt.Fprintf(w, "extender_processing_seconds_count{verb=%q} %d\n", verb, t.requests)
	}
	for verb, t := range s.timings {
		fmt.Fprintf(w, "extender_lock_wait_seconds_total{verb=%q} %g\n", verb, t.wait.Seconds())
	}
	for reason, count := range s.rejections {
		fmt.Fprintf(w, "extender_filter_rejected_nodes_total{reason=%q} %d\n", reason, count)
	}
	fmt.Fprintf(w, "extender_profile_fallback_total %d\nextender_prioritize_errors_total %d\nextender_lock_expirations_total %d\n",
		s.fallbacks, s.priorityErrors, expired)
	usage := make(map[string]int)
	counts := make(map[entryState]int)
	oldest := make(map[entryState]float64)
	for _, entry := range s.ledger {
		if entry.State == released {
			continue
		}
		usage[entry.Node] += entry.VRAM
		counts[entry.State]++
		if !entry.UnresolvedSince.IsZero() {
			oldest[entry.State] = max(oldest[entry.State], time.Since(entry.UnresolvedSince).Seconds())
		}
	}
	for node, total := range usage {
		fmt.Fprintf(w, "extender_ledger_vram_mib{node=%q} %d\n", node, total)
	}
	for state, count := range counts {
		fmt.Fprintf(w, "extender_ledger_entries{state=%q} %d\n", state, count)
		fmt.Fprintf(w, "extender_unresolved_age_seconds{state=%q} %g\n", state, oldest[state])
	}
	fmt.Fprintf(w, "extender_storage_errors_total %d\n", s.storageErrors)
	ready := 0
	if s.ready.Load() {
		ready = 1
	}
	fmt.Fprintf(w, "extender_ready %d\n", ready)
	duration := time.Duration(s.recoveryDuration.Load())
	if duration == 0 {
		duration = time.Since(s.started)
	}
	fmt.Fprintf(w, "extender_initial_recovery_seconds %g\n", duration.Seconds())
}
