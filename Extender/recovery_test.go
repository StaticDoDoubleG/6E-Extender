package main

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	v1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/tools/cache"
	ext "k8s.io/kube-scheduler/extender/v1"
)

func recoveryFixture(t *testing.T, memory string) (*server, *v1.Pod) {
	t.Helper()
	nodes := cache.NewStore(cache.MetaNamespaceKeyFunc)
	pods := cache.NewStore(cache.MetaNamespaceKeyFunc)
	for _, name := range []string{"fast", "other"} {
		_ = nodes.Add(&v1.Node{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{
			"nvidia.com/gpu.product": "NVIDIA-GeForce-RTX-3070-SHARED", "nvidia.com/gpu.memory": memory,
		}}})
	}
	pod := testPod()
	_ = pods.Add(pod)
	s := newServer(sampleProfiles(t), nodes, pods, func(_ context.Context, b *v1.Binding) error {
		value, _, _ := pods.GetByKey(b.Namespace + "/" + b.Name)
		actual := value.(*v1.Pod).DeepCopy()
		actual.Spec.NodeName = b.Target.Name
		return pods.Update(actual)
	})
	enableTestLedger(t, s)
	return s, pod
}

func bindingFor(pod *v1.Pod, node string) ext.ExtenderBindingArgs {
	return ext.ExtenderBindingArgs{PodUID: pod.UID, PodName: pod.Name, PodNamespace: pod.Namespace, Node: node}
}

func pendingEntry(s *server, pod *v1.Pod) ledgerEntry {
	now := time.Now().UTC()
	return ledgerEntry{UID: pod.UID, Name: pod.Name, Namespace: pod.Namespace, Model: "qwen2.5-3b", Context: 4096,
		Node: "fast", VRAM: 2244, Profile: (*s.table.Load()).version(), State: reserved, Created: now, UnresolvedSince: now,
	}
}

func restartTestServer(t *testing.T, old *server) *server {
	t.Helper()
	path := strings.TrimSuffix(old.store.lock.Path(), ".lock")
	old.ready.Store(false)
	if err := old.store.close(); err != nil {
		t.Fatal(err)
	}
	store, err := openLedger(path, "test-ledger", false)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.close() })
	next := newServer(*old.table.Load(), old.nodes, old.pods, old.bindPod)
	next.store, next.getPod = store, old.getPod
	entries, err := store.load()
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		next.ledger[entry.UID] = entry
	}
	if err := next.recover(context.Background()); err != nil {
		t.Fatal(err)
	}
	return next
}

func TestRestartResumesReservationBeforeAnyBind(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	entry := pendingEntry(s, pod)
	if err := s.saveLocked(entry, "test", "crash before API send"); err != nil {
		t.Fatal(err)
	}
	next := restartTestServer(t, s)
	if !next.ready.Load() || next.ledger[pod.UID].State != reserved {
		t.Fatal("startup did not preserve reservation")
	}
	if result := next.bind(context.Background(), bindingFor(pod, "fast")); result.Error != "" {
		t.Fatal(result.Error)
	}
	records, err := next.store.load()
	if err != nil || len(records) != 1 || records[0].State != confirmed {
		t.Fatalf("restarted Bind not committed: %+v %v", records, err)
	}
}

func TestForcedDeletionSurvivesRestart(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error != "" {
		t.Fatal(result.Error)
	}
	_ = s.pods.Delete(pod)
	s.deletePod(pod)
	next := restartTestServer(t, s)
	entry := next.ledger[pod.UID]
	if entry.State != needsReview || entry.VRAM != 2244 {
		t.Fatalf("orphan lost on restart: %+v", entry)
	}
	nodes, _ := next.candidates([]string{"fast"}, "other-uid")
	if len(nodes["fast"].pods) != 1 || nodes["fast"].pods[0].vram != 2244 {
		t.Fatal("orphan absent from capacity calculation")
	}
}

func TestRecoveryOnlyObservesAndNeverSendsBind(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_ = s.saveLocked(pendingEntry(s, pod), "test", "pending reservation")
	s.bindPod = func(context.Context, *v1.Binding) error { t.Error("background recovery sent Bind"); return nil }
	originalGet := s.getPod
	observed := make(chan struct{}, 1)
	s.getPod = func(ctx context.Context, ns, name string) (*v1.Pod, error) {
		select {
		case observed <- struct{}{}:
		default:
		}
		return originalGet(ctx, ns, name)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); s.runRecovery(ctx) }()
	select {
	case <-observed:
	case <-time.After(3 * time.Second):
		t.Error("API observation did not run")
	}
	cancel()
	<-done
	if got := s.ledger[pod.UID]; got.State != reserved || got.VRAM != 2244 {
		t.Fatalf("reservation changed: %+v", got)
	}
}

func TestConcurrentSchedulerRetriesCompeteSafely(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_ = s.saveLocked(pendingEntry(s, pod), "test", "pending recovery")
	started, finish := make(chan struct{}), make(chan struct{})
	s.bindPod = func(context.Context, *v1.Binding) error { close(started); <-finish; return nil }
	done := make(chan ext.ExtenderBindingResult, 1)
	go func() { done <- s.bind(context.Background(), bindingFor(pod, "fast")) }()
	<-started
	if result := s.bind(context.Background(), bindingFor(pod, "other")); result.Error == "" {
		t.Fatal("conflicting scheduler Bind accepted")
	}
	close(finish)
	if result := <-done; result.Error != "" {
		t.Fatal(result.Error)
	}
	if s.activeCountLocked() != 1 || s.ledger[pod.UID].Node != "fast" {
		t.Fatal("reservation duplicated")
	}
}
func TestPersistentReservationAndNodeRestriction(t *testing.T) {
	s, pod := recoveryFixture(t, "3000")
	s.bindPod = func(context.Context, *v1.Binding) error { return errors.New("response lost") }
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error == "" {
		t.Fatal("expected uncertain response")
	}
	entry := s.ledger[pod.UID]
	if entry.State != reserved || entry.VRAM != 2244 {
		t.Fatalf("lost reservation: %+v", entry)
	}
	names := []string{"fast", "other"}
	var wait time.Duration
	filtered := s.filter(context.Background(), ext.ExtenderArgs{Pod: pod, NodeNames: &names}, &wait)
	if filtered.NodeNames == nil || !slices.Equal(*filtered.NodeNames, []string{"fast"}) {
		t.Fatalf("self reservation counted twice or node changed: %+v", filtered)
	}
	s.gate.release(pod.UID)
	if result := s.bind(context.Background(), bindingFor(pod, "other")); result.Error == "" {
		t.Fatal("changed reservation node")
	}
	next := pod.DeepCopy()
	next.UID, next.Name = "different", "different"
	_ = s.pods.Add(next)
	if result := s.bind(context.Background(), bindingFor(next, "fast")); result.Error == "" {
		t.Fatal("overcommitted held VRAM")
	}
	rows, err := s.store.load()
	if err != nil || len(rows) != 1 || rows[0].UID != pod.UID {
		t.Fatalf("durable rows: %v %v", rows, err)
	}
}

func TestConcurrentBindAndPostAPITermination(t *testing.T) {
	s, pod := recoveryFixture(t, "3000")
	entered, finish := make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	s.bindPod = func(context.Context, *v1.Binding) error {
		calls.Add(1)
		close(entered)
		<-finish
		return nil
	}
	done := make(chan ext.ExtenderBindingResult, 1)
	go func() { done <- s.bind(context.Background(), bindingFor(pod, "fast")) }()
	<-entered
	if got := s.bind(context.Background(), bindingFor(pod, "fast")); got.Error == "" {
		t.Fatal("concurrent UID Bind accepted")
	}
	next := pod.DeepCopy()
	next.UID, next.Name = "next", "next"
	_ = s.pods.Add(next)
	if got := s.bind(context.Background(), bindingFor(next, "fast")); got.Error == "" {
		t.Fatal("late Bind skipped capacity recheck")
	}
	ending := pod.DeepCopy()
	ending.Spec.NodeName = "fast"
	ending.Status.Phase = v1.PodSucceeded
	s.observePod(ending)
	close(finish)
	if got := <-done; got.Error != "" {
		t.Fatal(got.Error)
	}
	if calls.Load() != 1 || s.ledger[pod.UID].State != released {
		t.Fatal("late response resurrected released entry")
	}
}

func TestLostResponseReconcilesAPIAssignment(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	s.bindPod = func(_ context.Context, b *v1.Binding) error {
		actual := pod.DeepCopy()
		actual.Spec.NodeName = b.Target.Name
		_ = s.pods.Update(actual)
		return errors.New("connection closed after API commit")
	}
	if got := s.bind(context.Background(), bindingFor(pod, "fast")); got.Error != "" {
		t.Fatal(got.Error)
	}
	if s.ledger[pod.UID].State != confirmed {
		t.Fatal("API success not reconciled")
	}
}

func TestStorageFailureBlocksBindAndHTTP(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	called := false
	s.bindPod = func(context.Context, *v1.Binding) error { called = true; return nil }
	_ = s.store.db.Close()
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error == "" {
		t.Fatal("write failure ignored")
	}
	if called || s.ready.Load() || s.storageErrors != 1 {
		t.Fatal("failed to fail closed")
	}
	rec := httptest.NewRecorder()
	s.routes().ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/p1/filter", strings.NewReader("{}")))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("status %d", rec.Code)
	}
}

func TestRecoveryKeepsMissingUID(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	entry := pendingEntry(s, pod)
	if err := s.saveLocked(entry, "test", "before restart"); err != nil {
		t.Fatal(err)
	}
	_ = s.pods.Delete(pod)
	s.ready.Store(false)
	if err := s.recover(context.Background()); err != nil {
		t.Fatal(err)
	}
	if got := s.ledger[pod.UID]; got.State != needsReview || got.VRAM != 2244 {
		t.Fatalf("missing pod reservation lost: %+v", got)
	}
	replacement := pod.DeepCopy()
	replacement.UID = "new-uid"
	_ = s.pods.Add(replacement)
	if _, err := s.reconcilePod(context.Background(), pod.UID); !errors.Is(err, errUIDChanged) {
		t.Fatalf("got %v", err)
	}
	if s.ledger[pod.UID].State != needsReview {
		t.Fatal("replacement resolved old reservation")
	}
}

func TestSchedulerRetriesKeepReservationUntilLateAssignment(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	s.bindPod = func(context.Context, *v1.Binding) error { return errors.New("API response unavailable") }
	for i := 0; i < 7; i++ {
		if got := s.bind(context.Background(), bindingFor(pod, "fast")); got.Error == "" {
			t.Fatal("expected API error")
		}
	}
	if got := s.ledger[pod.UID]; got.State != reserved || s.activeCountLocked() != 1 {
		t.Fatalf("scheduler retries lost reservation: %+v", got)
	}
	late := pod.DeepCopy()
	late.Spec.NodeName = "other"
	_ = s.pods.Update(late)
	if _, err := s.reconcilePod(context.Background(), pod.UID); err != nil {
		t.Fatal(err)
	}
	if got := s.ledger[pod.UID]; got.State != confirmed || got.Node != "other" || s.activeCountLocked() != 1 {
		t.Fatalf("late assignment not reconciled: %+v", got)
	}
}

func TestRecoveryAPIFailureBlocksReadiness(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_ = s.saveLocked(pendingEntry(s, pod), "test", "pending")
	s.getPod = func(context.Context, string, string) (*v1.Pod, error) { return nil, errors.New("API unreachable") }
	s.ready.Store(false)
	if err := s.recover(context.Background()); err == nil || s.ready.Load() {
		t.Fatal("recovery ignored API failure")
	}
}

func TestManualReleaseRequiresHoldDeletionAndEvidence(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_ = s.saveLocked(pendingEntry(s, pod), "test", "pending")
	entries, _ := s.store.load()
	o := options{releaseUID: string(pod.UID), actor: "operator", evidence: "runtime verified"}
	if err := manageLedger(context.Background(), s.store, entries, o, s.getPod); err == nil {
		t.Fatal("release without hold")
	}
	o.reviewUID, o.releaseUID = string(pod.UID), ""
	if err := manageLedger(context.Background(), s.store, entries, o, nil); err != nil {
		t.Fatal(err)
	}
	entries, _ = s.store.load()
	o.reviewUID, o.releaseUID = "", string(pod.UID)
	if err := manageLedger(context.Background(), s.store, entries, o, s.getPod); err == nil {
		t.Fatal("released existing UID")
	}
	_ = s.pods.Delete(pod)
	o.evidence = ""
	if err := manageLedger(context.Background(), s.store, entries, o, s.getPod); err == nil {
		t.Fatal("release without evidence")
	}
	o.evidence = "UID deleted and runtime container terminated"
	if err := manageLedger(context.Background(), s.store, entries, o, s.getPod); err != nil {
		t.Fatal(err)
	}
	entries, _ = s.store.load()
	if entries[0].State != released {
		t.Fatal("release not persisted")
	}
	var audits int
	if err := s.store.db.QueryRow("SELECT count(*) FROM history WHERE actor='operator'").Scan(&audits); err != nil || audits != 2 {
		t.Fatalf("audit records %d %v", audits, err)
	}
}

func TestLedgerIdentityOwnershipAndMissingFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "ledger.db")
	if store, err := openLedger(path, "id", false); err == nil {
		store.close()
		t.Fatal("created missing DB")
	}
	store, err := openLedger(path, "id", true)
	if err != nil {
		t.Fatal(err)
	}
	if duplicate, err := openLedger(path, "id", false); err == nil {
		duplicate.close()
		t.Fatal("duplicate owner")
	}
	_ = store.close()
	if wrong, err := openLedger(path, "other-id", false); err == nil {
		wrong.close()
		t.Fatal("wrong ledger identity")
	}
	reopened, err := openLedger(path, "id", false)
	if err != nil {
		t.Fatal(err)
	}
	defer reopened.close()
}

func TestLedgerSurvivesAbruptExit(t *testing.T) {
	path := filepath.Join(t.TempDir(), "ledger.db")
	store, err := openLedger(path, "crash-test", true)
	if err != nil {
		t.Fatal(err)
	}
	_ = store.close()
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	child := exec.Command(executable, "-test.run=^TestCrashWriter$")
	child.Env = append(os.Environ(), "EXTENDER_CRASH_LEDGER="+path)
	err = child.Run()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 37 {
		t.Fatalf("child result: %v", err)
	}
	store, err = openLedger(path, "crash-test", false)
	if err != nil {
		t.Fatal(err)
	}
	defer store.close()
	entries, err := store.load()
	if err != nil || len(entries) != 1 || entries[0].State != reserved {
		t.Fatalf("lost committed reservation after crash: %v %v", entries, err)
	}
}

func TestTransactionRollbackBeforeBind(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_, err := s.store.db.Exec("CREATE TRIGGER fail_audit BEFORE INSERT ON history BEGIN SELECT RAISE(ABORT, 'injected write failure'); END")
	if err != nil {
		t.Fatal(err)
	}
	called := false
	s.bindPod = func(context.Context, *v1.Binding) error { called = true; return nil }
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error == "" || called || s.ready.Load() {
		t.Fatal("Bind continued after partial transaction failure")
	}
	entries, err := s.store.load()
	if err != nil || len(entries) != 0 || len(s.ledger) != 0 {
		t.Fatalf("transaction partially committed: %+v %v", entries, err)
	}
}

func TestProfileReloadAfterReleasedTombstone(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	if result := s.bind(context.Background(), bindingFor(pod, "fast")); result.Error != "" {
		t.Fatal(result.Error)
	}
	finished := pod.DeepCopy()
	finished.Spec.NodeName, finished.Status.Phase = "fast", v1.PodSucceeded
	s.observePod(finished)
	if len(s.ledger) != 1 || s.activeCountLocked() != 0 {
		t.Fatal("expected durable released tombstone")
	}
	original, err := os.ReadFile("../Contracts/sample_profile.json")
	if err != nil {
		t.Fatal(err)
	}
	modified := bytes.Replace(original, []byte("2244"), []byte("2344"), -1)
	path := filepath.Join(t.TempDir(), "profile.json")
	if err := os.WriteFile(path, modified, 0600); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan struct{})
	go func() { defer close(done); s.watchProfile(ctx, path, original) }()
	defer func() { cancel(); <-done }()
	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		vram, _ := (*s.table.Load()).vram("qwen2.5-3b", "rtx3070", 4096)
		if vram == 2344 {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("released tombstone blocked profile refresh")
}

func TestReservationsAlsoProtectGPUDeviceSlots(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	value, _, _ := s.nodes.GetByKey("fast")
	node := value.(*v1.Node).DeepCopy()
	node.Status.Allocatable = v1.ResourceList{"nvidia.com/gpu": resource.MustParse("1")}
	node.Status.Conditions = []v1.NodeCondition{{Type: v1.NodeReady, Status: v1.ConditionTrue}}
	_ = s.nodes.Update(node)
	pod.Spec.Containers[0].Resources.Requests = v1.ResourceList{"nvidia.com/gpu": resource.MustParse("1")}
	_ = s.pods.Update(pod)
	s.bindPod = func(context.Context, *v1.Binding) error { return errors.New("unknown result") }
	_ = s.bind(context.Background(), bindingFor(pod, "fast"))
	if s.ledger[pod.UID].GPUSlots != 1 {
		t.Fatal("device slot reservation not durable")
	}
	next := pod.DeepCopy()
	next.Name, next.UID = "next", "next"
	_ = s.pods.Add(next)
	if got := s.bind(context.Background(), bindingFor(next, "fast")); !strings.Contains(got.Error, "slot") {
		t.Fatalf("VRAM fits but device slot must be rejected: %+v", got)
	}
	var wait time.Duration
	names := []string{"fast"}
	got := s.filter(context.Background(), ext.ExtenderArgs{Pod: pod, NodeNames: &names}, &wait)
	if got.NodeNames == nil || len(*got.NodeNames) != 1 {
		t.Fatal("own GPU slot counted twice")
	}
	s.gate.release(pod.UID)
}

func TestCrashWriter(t *testing.T) {
	path := os.Getenv("EXTENDER_CRASH_LEDGER")
	if path == "" {
		t.Skip("subprocess helper")
	}
	store, err := openLedger(path, "crash-test", false)
	if err != nil {
		os.Exit(38)
	}
	now := time.Now().UTC()
	entry := ledgerEntry{UID: types.UID("crash"), Name: "crash", Namespace: "exp", Node: "fast",
		Model: "qwen2.5-3b", Context: 4096, VRAM: 2244, Profile: "test", State: reserved,
		Created: now, UnresolvedSince: now,
	}
	if err := store.save(context.Background(), entry, "test", "commit immediately before crash"); err != nil {
		os.Exit(39)
	}
	// No Close or Unlock: simulate process failure after durable reservation,
	// before any API Bind has been issued.
	os.Exit(37)
}

func TestDeletedAndTerminatingPodsNeverRetried(t *testing.T) {
	s, pod := recoveryFixture(t, "8192")
	_ = s.saveLocked(pendingEntry(s, pod), "test", "pending")
	deleting := pod.DeepCopy()
	now := metav1.Now()
	deleting.DeletionTimestamp = &now
	_ = s.pods.Update(deleting)
	s.bindPod = func(context.Context, *v1.Binding) error { t.Fatal("Bind on deleting pod"); return nil }
	_ = s.bind(context.Background(), bindingFor(pod, "fast"))
	if s.ledger[pod.UID].State != needsReview {
		t.Fatal("deleting pod not held")
	}
	_ = s.pods.Delete(deleting)
	_, err := s.reconcilePod(context.Background(), pod.UID)
	if !apierrors.IsNotFound(err) || s.activeCountLocked() != 1 {
		t.Fatal("forced deletion freed VRAM")
	}
}
