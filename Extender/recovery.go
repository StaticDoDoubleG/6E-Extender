package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"slices"
	"strings"
	"time"

	v1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	ext "k8s.io/kube-scheduler/extender/v1"
)

var errUIDChanged = errors.New("pod UID changed")

func (p profiles) version() string {
	var parts []string
	for _, rows := range p {
		for _, row := range rows {
			data, _ := json.Marshal(row)
			parts = append(parts, string(data))
		}
	}
	slices.Sort(parts)
	return fmt.Sprintf("%x", sha256.Sum256([]byte(fmt.Sprint(parts))))
}

// All entry changes, including terminal tombstones, are durable before they are
// published in memory. Callers hold s.mu. A failed commit poisons this process.
func (s *server) saveLocked(entry ledgerEntry, actor, reason string) error {
	if s.failure != nil {
		return s.failure
	}
	if current, exists := s.ledger[entry.UID]; exists && current == entry {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := s.store.save(ctx, entry, actor, reason); err != nil {
		s.storageErrors++
		s.failure = fmt.Errorf("durable ledger write failed: %w", err)
		s.ready.Store(false)
		log.Print(s.failure)
		return s.failure
	}
	s.ledger[entry.UID] = entry
	return nil
}

func (s *server) activeCountLocked() int {
	count := 0
	for _, entry := range s.ledger {
		if entry.State != released {
			count++
		}
	}
	return count
}

func (s *server) candidateLocked(name string, exclude types.UID) (candidate, error) {
	value, exists, _ := s.nodes.GetByKey(name)
	if !exists {
		return candidate{}, fmt.Errorf("node %s is absent from cache", name)
	}
	node := value.(*v1.Node)
	gpu, valid := parseNode(node)
	if !valid {
		return candidate{}, fmt.Errorf("GPU metadata unavailable for %s", name)
	}
	c := candidate{gpuNode: gpu}
	capacity := node.Status.Allocatable[v1.ResourceName("nvidia.com/gpu")]
	c.gpuSlots = capacity.Value()
	for _, condition := range node.Status.Conditions {
		if condition.Type == v1.NodeReady {
			c.ready = condition.Status == v1.ConditionTrue && !node.Spec.Unschedulable && node.DeletionTimestamp == nil
		}
	}
	uids := make([]types.UID, 0, len(s.ledger))
	for uid := range s.ledger {
		uids = append(uids, uid)
	}
	slices.Sort(uids)
	for _, uid := range uids {
		entry := s.ledger[uid]
		if uid != exclude && entry.Node == name && entry.State != released {
			c.usedSlots += entry.GPUSlots
			c.pods = append(c.pods, placement{workload: workload{model: entry.Model, context: entry.Context,
				rate: s.plannedRateLocked(entry)}, vram: entry.VRAM})
		}
	}
	return c, nil
}

func (s *server) candidates(names []string, uid types.UID) (map[string]candidate, ledgerEntry) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	result := make(map[string]candidate)
	for _, name := range names {
		if c, err := s.candidateLocked(name, uid); err == nil {
			result[name] = c
		}
	}
	entry := s.ledger[uid]
	if entry.State == released {
		entry.State = needsReview
	}
	return result, entry
}

func (s *server) observePod(pod *v1.Pod) {
	if !managed(pod) {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	entry, known := s.ledger[pod.UID]
	if known && entry.State == released {
		return
	}
	if terminated(pod) {
		if known {
			entry.State = released
			entry.LastError = ""
			_ = s.saveLocked(entry, "informer", "runtime termination confirmed")
		}
		return
	}
	if pod.Spec.NodeName == "" {
		if known && pod.DeletionTimestamp != nil {
			entry.State, entry.LastError = needsReview, "pod is deleting; termination unconfirmed"
			_ = s.saveLocked(entry, "informer", entry.LastError)
		}
		return
	}
	work, err := parsePod(pod)
	if err != nil {
		s.failure = fmt.Errorf("cannot account for assigned pod %s/%s: %w", pod.Namespace, pod.Name, err)
		s.ready.Store(false)
		log.Print(s.failure)
		return
	}
	if work.model == "" {
		return
	}
	if !known || entry.Node != pod.Spec.NodeName {
		c, err := s.candidateLocked(pod.Spec.NodeName, pod.UID)
		if err != nil {
			s.failure = err
			s.ready.Store(false)
			log.Print(err)
			return
		}
		vram, err := (*s.table.Load()).vram(work.model, c.gpu, work.context)
		if err != nil {
			s.failure = err
			s.ready.Store(false)
			log.Print(err)
			return
		}
		if known {
			log.Printf("placement differs from reservation uid=%s reserved=%s actual=%s", pod.UID, entry.Node, pod.Spec.NodeName)
		}
		created := time.Now().UTC()
		if known {
			created = entry.Created
		}
		entry = ledgerEntry{
			UID: pod.UID, Name: pod.Name, Namespace: pod.Namespace, Model: work.model, Context: work.context,
			Node: pod.Spec.NodeName, VRAM: vram, Profile: (*s.table.Load()).version(), Created: created,
			ManualHold: entry.ManualHold,
			GPUSlots:   gpuRequest(pod),
		}
	}
	entry.State = confirmed
	entry.UnresolvedSince = time.Time{}
	entry.LastError = ""
	if pod.Status.Phase == v1.PodFailed {
		entry.State, entry.LastError = needsReview, "failed pod without reliable runtime termination"
		entry.UnresolvedSince = entry.Created
	}
	if entry.ManualHold {
		entry.State, entry.LastError = needsReview, "operator hold"
		entry.UnresolvedSince = entry.Created
	}
	_ = s.saveLocked(entry, "informer", "API assignment observed")
}

func (s *server) markReview(uid types.UID, reason string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	entry, exists := s.ledger[uid]
	if !exists || entry.State == released {
		return
	}
	entry.State = needsReview
	entry.LastError = reason
	if entry.UnresolvedSince.IsZero() {
		entry.UnresolvedSince = time.Now().UTC()
	}
	_ = s.saveLocked(entry, "recovery", reason)
}

func (s *server) deletePod(pod *v1.Pod) {
	if terminated(pod) {
		s.observePod(pod)
		return
	}
	s.markReview(pod.UID, "API deletion without confirmed runtime termination")
}

func (s *server) reconcilePod(ctx context.Context, uid types.UID) (*v1.Pod, error) {
	s.mu.RLock()
	entry, exists := s.ledger[uid]
	s.mu.RUnlock()
	if !exists || entry.State == released {
		return nil, fmt.Errorf("no active entry for %s", uid)
	}
	pod, err := s.getPod(ctx, entry.Namespace, entry.Name)
	if apierrors.IsNotFound(err) {
		s.markReview(uid, "pod absent from API; runtime termination unconfirmed")
		return nil, err
	}
	if err != nil {
		s.mu.Lock()
		current := s.ledger[uid]
		if current.State != released {
			current.LastError = "API recheck failed: " + err.Error()
			_ = s.saveLocked(current, "recovery", "API recheck failed")
		}
		s.mu.Unlock()
		return nil, err
	}
	if pod.UID != uid {
		s.markReview(uid, "name reused by another UID; runtime termination unconfirmed")
		return nil, errUIDChanged
	}
	s.observePod(pod)
	return pod, nil
}

func (s *server) recover(ctx context.Context) error {
	// Initial informer handlers may already have imported current assignments.
	// Re-read all Pod objects to merge them with the durable records.
	for _, value := range s.pods.List() {
		s.observePod(value.(*v1.Pod))
	}
	s.mu.RLock()
	var uids []types.UID
	for uid, entry := range s.ledger {
		if entry.State != released {
			uids = append(uids, uid)
		}
	}
	s.mu.RUnlock()
	for _, uid := range uids {
		check, cancel := context.WithTimeout(ctx, 10*time.Second)
		_, err := s.reconcilePod(check, uid)
		cancel()
		if err != nil && !apierrors.IsNotFound(err) && !errors.Is(err, errUIDChanged) {
			return fmt.Errorf("initial API reconciliation: %w", err)
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.failure != nil {
		return s.failure
	}
	s.ready.Store(true)
	return nil
}

// bind is called only by kube-scheduler after its scheduling cycle. Recovery
// only reconciles API state; it never bypasses the scheduler by sending Bind.
func (s *server) bind(ctx context.Context, args ext.ExtenderBindingArgs) ext.ExtenderBindingResult {
	defer s.gate.release(args.PodUID)
	if !s.ready.Load() {
		return ext.ExtenderBindingResult{Error: "ledger not ready"}
	}
	if args.PodUID == "" || args.Node == "" || args.PodName == "" || args.PodNamespace == "" {
		return ext.ExtenderBindingResult{Error: "UID, pod name, namespace and node required"}
	}
	if s.namespace != "" && args.PodNamespace != s.namespace {
		return ext.ExtenderBindingResult{Error: "pod is outside the experiment namespace"}
	}
	s.mu.Lock()
	if s.inFlight[args.PodUID] {
		s.mu.Unlock()
		return ext.ExtenderBindingResult{Error: "Bind for this UID is already in flight"}
	}
	s.inFlight[args.PodUID] = true
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		delete(s.inFlight, args.PodUID)
		s.mu.Unlock()
	}()

	pod, err := s.getPod(ctx, args.PodNamespace, args.PodName)
	if err != nil {
		if apierrors.IsNotFound(err) {
			s.markReview(args.PodUID, "Bind target absent from API")
		}
		return ext.ExtenderBindingResult{Error: err.Error()}
	}
	if pod.UID != args.PodUID {
		s.markReview(args.PodUID, "pod name reused")
		return ext.ExtenderBindingResult{Error: "pod UID changed"}
	}
	if pod.Spec.NodeName != "" {
		s.observePod(pod)
		if pod.Spec.NodeName == args.Node {
			return ext.ExtenderBindingResult{}
		}
		return ext.ExtenderBindingResult{Error: "pod already assigned to another node"}
	}
	if pod.DeletionTimestamp != nil || pod.Status.Phase == v1.PodFailed || pod.Status.Phase == v1.PodSucceeded {
		s.markReview(pod.UID, "pod deleting or terminated")
		return ext.ExtenderBindingResult{Error: "pod deleting or terminated"}
	}
	work, err := parsePod(pod)
	if err != nil {
		return ext.ExtenderBindingResult{Error: err.Error()}
	}
	if !managed(pod) {
		return ext.ExtenderBindingResult{Error: "unexpected schedulerName"}
	}

	s.mu.Lock()
	entry, exists := s.ledger[args.PodUID]
	if s.failure != nil || !s.ready.Load() {
		s.mu.Unlock()
		return ext.ExtenderBindingResult{Error: "ledger unavailable"}
	}
	if exists && (entry.State == needsReview || entry.State == released || entry.Node != args.Node ||
		entry.Namespace != args.PodNamespace || entry.Name != args.PodName) {
		s.mu.Unlock()
		return ext.ExtenderBindingResult{Error: "existing entry prevents this Bind"}
	}
	if exists && entry.State == confirmed {
		s.mu.Unlock()
		return ext.ExtenderBindingResult{Error: "API/cache disagreement with confirmed entry"}
	}
	// Non-model pods are passed through without a VRAM reservation.
	if work.model != "" {
		c, err := s.candidateLocked(args.Node, pod.UID)
		if err == nil && !c.fitsSlots(gpuRequest(pod)) {
			err = fmt.Errorf("GPU node unavailable or slot budget exhausted before Bind")
		}
		if err == nil {
			var total int
			total, err = predictedVRAM(*s.table.Load(), c, work)
			if exists && err == nil {
				var fresh int
				fresh, err = (*s.table.Load()).vram(work.model, c.gpu, work.context)
				total += entry.VRAM - fresh
			}
			if err == nil && total+(len(c.pods)+1)*podMargin > c.memory-nodeMargin {
				err = fmt.Errorf("VRAM budget exhausted before Bind")
			}
		}
		if err == nil && pod.Spec.SchedulerName == "sched-p2" {
			_, err = rankCandidate(*s.table.Load(), c, work, func(model, gpu string, peers []string) (performance, error) {
				value, fallback, lookupErr := (*s.table.Load()).speed(model, gpu, peers)
				if fallback {
					s.fallbacks++ // s.mu is held by the caller.
				}
				return value, lookupErr
			})
		}
		if err != nil {
			s.mu.Unlock()
			return ext.ExtenderBindingResult{Error: err.Error()}
		}
		if !exists {
			vram, _ := (*s.table.Load()).vram(work.model, c.gpu, work.context)
			now := time.Now().UTC()
			entry = ledgerEntry{UID: pod.UID, Name: pod.Name, Namespace: pod.Namespace,
				Model: work.model, Context: work.context, Node: args.Node, VRAM: vram,
				GPUSlots: gpuRequest(pod),
				Profile:  (*s.table.Load()).version(), State: reserved, Created: now, UnresolvedSince: now,
			}
		}
		if err := s.saveLocked(entry, "bind", "reserve before API Bind"); err != nil {
			s.mu.Unlock()
			return ext.ExtenderBindingResult{Error: err.Error()}
		}
	}
	s.mu.Unlock()
	binding := &v1.Binding{
		ObjectMeta: metav1.ObjectMeta{Name: args.PodName, Namespace: args.PodNamespace, UID: args.PodUID},
		Target:     v1.ObjectReference{Kind: "Node", Name: args.Node},
	}
	if err := s.bindPod(ctx, binding); err != nil {
		if work.model != "" {
			// The transport result is not proof that the API operation failed.
			check, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			observed, _ := s.reconcilePod(check, args.PodUID)
			cancel()
			if observed != nil && observed.Spec.NodeName == args.Node {
				return ext.ExtenderBindingResult{}
			}
			s.mu.Lock()
			current := s.ledger[args.PodUID]
			if current.State == reserved {
				current.LastError = err.Error()
				_ = s.saveLocked(current, "bind", "Bind result unresolved")
			}
			s.mu.Unlock()
		}
		return ext.ExtenderBindingResult{Error: err.Error()}
	}
	if work.model != "" {
		s.mu.Lock()
		current := s.ledger[args.PodUID]
		// A terminal event or operator hold may have arrived during the call.
		if current.State == reserved {
			current.State, current.LastError = confirmed, ""
			current.UnresolvedSince = time.Time{}
			if err := s.saveLocked(current, "bind", "API Bind succeeded"); err != nil {
				s.mu.Unlock()
				return ext.ExtenderBindingResult{Error: err.Error()}
			}
		}
		s.mu.Unlock()
	}
	return ext.ExtenderBindingResult{}
}

func (s *server) runRecovery(ctx context.Context) {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case now := <-ticker.C:
			if !s.ready.Load() {
				continue
			}
			s.mu.Lock()
			var checks []ledgerEntry
			for uid, entry := range s.ledger {
				if entry.State == released {
					continue
				}
				if !entry.UnresolvedSince.IsZero() && now.Sub(entry.UnresolvedSince) >= s.warnAfter && now.Sub(s.warned[uid]) >= s.recheckEvery {
					log.Printf("unresolved ledger entry uid=%s node=%s state=%s vram=%d error=%q",
						uid, entry.Node, entry.State, entry.VRAM, entry.LastError)
					s.warned[uid] = now
				}
				if !now.Before(s.recheck[uid]) {
					checks = append(checks, entry)
					s.recheck[uid] = now.Add(s.recheckEvery)
				}
			}
			s.mu.Unlock()
			for _, entry := range checks {
				check, cancel := context.WithTimeout(ctx, 10*time.Second)
				_, _ = s.reconcilePod(check, entry.UID)
				cancel()
			}
		}
	}
}

// plannedRateLocked reads the planned request rate of a ledger entry's live Pod.
// The ledger does not persist rates, so a Pod absent from the cache counts as no load.
func (s *server) plannedRateLocked(entry ledgerEntry) float64 {
	if s.pods == nil {
		return 0
	}
	value, exists, _ := s.pods.GetByKey(entry.Namespace + "/" + entry.Name)
	if !exists {
		return 0
	}
	pod := value.(*v1.Pod)
	if pod.UID != entry.UID {
		return 0
	}
	rate, err := requestRate(pod)
	if err != nil {
		return 0
	}
	return rate
}

// pendingP2 lists P2 model Pods that still wait for a node, excluding one UID and
// Pods already reserved in the ledger, which candidates count on their node.
func (s *server) pendingP2(exclude types.UID) []workload {
	s.mu.RLock()
	defer s.mu.RUnlock()
	var result []workload
	if s.pods == nil {
		return result
	}
	values := s.pods.List()
	pods := make([]*v1.Pod, 0, len(values))
	for _, value := range values {
		pods = append(pods, value.(*v1.Pod))
	}
	// Keep the stranded count independent of cache iteration order.
	slices.SortFunc(pods, func(a, b *v1.Pod) int { return strings.Compare(string(a.UID), string(b.UID)) })
	for _, pod := range pods {
		if pod.UID == exclude || pod.Spec.SchedulerName != "sched-p2" || pod.Spec.NodeName != "" ||
			pod.DeletionTimestamp != nil || terminated(pod) {
			continue
		}
		if entry, known := s.ledger[pod.UID]; known && entry.State != released {
			continue
		}
		work, err := parsePod(pod)
		if err != nil || work.model == "" {
			continue
		}
		result = append(result, work)
	}
	return result
}
