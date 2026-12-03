package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	v1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/tools/cache"
	ext "k8s.io/kube-scheduler/extender/v1"
)

func enableTestLedger(t *testing.T, s *server) {
	t.Helper()
	store, err := openLedger(filepath.Join(t.TempDir(), "ledger.db"), "test-ledger", true)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.close() })
	s.store = store
	s.getPod = func(_ context.Context, namespace, name string) (*v1.Pod, error) {
		value, exists, _ := s.pods.GetByKey(namespace + "/" + name)
		if !exists {
			return nil, apierrors.NewNotFound(schema.GroupResource{Resource: "pods"}, name)
		}
		return value.(*v1.Pod).DeepCopy(), nil
	}
	s.ready.Store(true)
}

func sampleProfiles(t *testing.T) profiles {
	t.Helper()
	data, err := os.ReadFile("../Contracts/sample_profile.json")
	if err != nil {
		t.Fatal(err)
	}
	p, err := parseProfiles(data)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func TestProfile(t *testing.T) {
	p := sampleProfiles(t)
	for context, want := range map[int]int{4096: 2158, 6144: 2238, 32768: 3174} {
		got, err := p.vram("qwen2.5-3b", "rtx3050-6g", context)
		if err != nil || got != want {
			t.Fatalf("ctx %d: got %d, %v; want %d", context, got, err, want)
		}
	}
	if _, err := p.vram("qwen2.5-3b", "rtx3050-6g", 4097*8); err == nil {
		t.Fatal("extrapolated VRAM")
	}
	perf, fallback, err := p.speed("qwen2.5-3b", "rtx3050-6g", []string{"qwen2.5-0.5b"})
	if err != nil || !fallback || perf.tps != 100 || perf.tpot != 43.7 {
		t.Fatalf("fallback: %v %v %v", perf, fallback, err)
	}
	if _, _, err := p.speed("qwen2.5-0.5b", "rtx3050-6g", nil); err == nil {
		t.Fatal("used another model's profile")
	}
}

func testPod() *v1.Pod {
	return &v1.Pod{
		ObjectMeta: metav1.ObjectMeta{Name: "new", Namespace: "exp", UID: "new"},
		Spec: v1.PodSpec{SchedulerName: "sched-p2", Containers: []v1.Container{
			{Name: "llama", Args: []string{"-m", "/models/qwen2.5-3b-instruct-q4_k_m.gguf"}},
		}},
	}
}

func TestParsePod(t *testing.T) {
	pod := testPod()
	got, err := parsePod(pod)
	if err != nil || got != (workload{model: "qwen2.5-3b", context: 4096}) {
		t.Fatalf("got %v, %v", got, err)
	}
	pod.Spec.Containers[0].Args = append(pod.Spec.Containers[0].Args, "-c", "8192")
	got, err = parsePod(pod)
	if err != nil || got.context != 8192 {
		t.Fatalf("got %v, %v", got, err)
	}
	pod.Spec.Containers[0].Args[3] = "0"
	if _, err := parsePod(pod); err == nil {
		t.Fatal("accepted invalid context")
	}
}

func TestGPUNodeAndProfileKeysAgree(t *testing.T) {
	for product, gpu := range map[string]string{
		"NVIDIA-GeForce-RTX-3070-SHARED":    "rtx3070",
		"NVIDIA-GeForce-RTX-3050-SHARED":    "rtx3050-6g",
		"NVIDIA-GeForce-GTX-1050-Ti-SHARED": "gtx1050ti",
	} {
		t.Run(product, func(t *testing.T) {
			node := &v1.Node{ObjectMeta: metav1.ObjectMeta{Labels: map[string]string{
				"nvidia.com/gpu.product": product, "nvidia.com/gpu.memory": "6144",
			}}}
			parsed, ok := parseNode(node)
			if !ok || parsed.gpu != gpu {
				t.Fatalf("node GPU: %v, %v; want %s", parsed, ok, gpu)
			}
			data, err := json.Marshal([]profileRow{{Model: "qwen2.5-3b", GPU: parsed.gpu,
				Context: 4096, VRAM: 2250, Corunners: []string{}}})
			if err != nil {
				t.Fatal(err)
			}
			profiles, err := parseProfiles(data)
			if err != nil {
				t.Fatal(err)
			}
			vram, err := profiles.vram("qwen2.5-3b", parsed.gpu, 4096)
			if err != nil || vram != 2250 {
				t.Fatalf("node/profile lookup mismatch: %d, %v", vram, err)
			}
		})
	}
}

func TestLegacyGPUIsRejected(t *testing.T) {
	for _, product := range []string{"NVIDIA-GeForce-GTX-1660-SUPER", "NVIDIA-GeForce-GTX-1660-SUPER-SHARED"} {
		node := &v1.Node{ObjectMeta: metav1.ObjectMeta{Labels: map[string]string{
			"nvidia.com/gpu.product": product, "nvidia.com/gpu.memory": "6144",
		}}}
		if _, ok := parseNode(node); ok {
			t.Fatalf("legacy GPU node accepted: %s", product)
		}
	}
	data, err := json.Marshal([]profileRow{{Model: "qwen2.5-3b", GPU: "gtx1660super",
		Context: 4096, VRAM: 2250, Corunners: []string{}}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := parseProfiles(data); err == nil {
		t.Fatal("legacy GPU profile accepted")
	}
}

func request[T any](t *testing.T, handler http.Handler, route string, args any) T {
	t.Helper()
	body, err := json.Marshal(args)
	if err != nil {
		t.Fatal(err)
	}
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, route, bytes.NewReader(body)))
	if rec.Code != http.StatusOK {
		t.Fatalf("%s: HTTP %d %s", route, rec.Code, rec.Body)
	}
	var result T
	if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	return result
}

func TestSchedulingHTTP(t *testing.T) {
	nodes := cache.NewStore(cache.MetaNamespaceKeyFunc)
	pods := cache.NewStore(cache.MetaNamespaceKeyFunc)
	for name, labels := range map[string][2]string{
		"fast":  {"NVIDIA-GeForce-RTX-3070-SHARED", "8192"},
		"slow":  {"NVIDIA-GeForce-RTX-3050-SHARED", "6144"},
		"exact": {"NVIDIA-GeForce-RTX-3050-SHARED", "2542"},
		"tight": {"NVIDIA-GeForce-RTX-3050-SHARED", "2541"},
	} {
		if err := nodes.Add(&v1.Node{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{
			"nvidia.com/gpu.product": labels[0], "nvidia.com/gpu.memory": labels[1],
		}}}); err != nil {
			t.Fatal(err)
		}
	}
	pod := testPod()
	if err := pods.Add(pod); err != nil {
		t.Fatal(err)
	}
	var apiError error
	s := newServer(sampleProfiles(t), nodes, pods, func(_ context.Context, b *v1.Binding) error {
		if b.UID != pod.UID || b.Target.Name != "fast" {
			t.Fatalf("bad binding: %v", b)
		}
		return apiError
	})
	enableTestLedger(t, s)
	h := s.routes()
	names := []string{"fast", "slow", "exact", "tight", "missing"}
	args := ext.ExtenderArgs{Pod: pod, NodeNames: &names}
	result := request[ext.ExtenderFilterResult](t, h, "/p2/filter", args)
	if result.Error != "" || result.NodeNames == nil || !slices.Equal(*result.NodeNames, []string{"fast", "slow", "exact"}) ||
		!strings.Contains(result.FailedNodes["tight"], "2285") ||
		result.FailedNodes["missing"] == "" {
		t.Fatalf("bad filter response: %+v", result)
	}
	args.NodeNames = result.NodeNames
	scores := request[ext.HostPriorityList](t, h, "/p2/prioritize", args)
	want := ext.HostPriorityList{{Host: "fast", Score: 10}, {Host: "slow", Score: 5}, {Host: "exact", Score: 0}}
	if !slices.Equal(scores, want) {
		t.Fatalf("scores: got %v, want %v", scores, want)
	}

	bind := ext.ExtenderBindingArgs{PodName: pod.Name, PodNamespace: pod.Namespace, PodUID: pod.UID, Node: "fast"}
	apiError = errors.New("bind rejected")
	if got := request[ext.ExtenderBindingResult](t, h, "/p2/bind", bind); got.Error != "bind rejected" || len(s.ledger) != 1 || s.ledger[pod.UID].State != reserved || s.gate.released != nil {
		t.Fatalf("failed bind state: %v, %v", got, s.ledger)
	}
	apiError = nil
	if got := request[ext.ExtenderBindingResult](t, h, "/p1/bind", bind); got.Error != "" || s.ledger[pod.UID].Node != "fast" {
		t.Fatalf("successful bind state: %v, %v", got, s.ledger)
	}
	nextPod := pod.DeepCopy()
	nextPod.Name, nextPod.UID = "next", "next"
	nextNames := []string{"fast", "slow"}
	nextArgs := ext.ExtenderArgs{Pod: nextPod, NodeNames: &nextNames}
	scores = request[ext.HostPriorityList](t, h, "/p2/prioritize", nextArgs)
	if !slices.Equal(scores, ext.HostPriorityList{{Host: "slow", Score: 10}, {Host: "fast", Score: 5}}) {
		t.Fatalf("did not account for existing pod's throughput loss: %v", scores)
	}
	ending := pod.DeepCopy()
	ending.Spec.NodeName = "fast"
	now := metav1.Now()
	ending.DeletionTimestamp = &now
	s.observePod(ending)
	s.deletePod(ending)
	if len(s.ledger) != 1 {
		t.Fatal("freed VRAM without termination confirmation")
	}
	ending.Status.Phase = v1.PodSucceeded
	s.observePod(ending)
	if s.activeCountLocked() != 0 {
		t.Fatal("kept VRAM after terminal update")
	}
}

func TestLexicographicRanking(t *testing.T) {
	ranks := []rank{
		{host: "violates", violations: 1, loss: -1},
		{host: "throughput", loss: 0.5},
		{host: "vram", utilization: 0.5},
		{host: "best", utilization: 0.3},
		{host: "tie", utilization: 0.3},
	}
	want := ext.HostPriorityList{
		{Host: "best", Score: 10}, {Host: "tie", Score: 10}, {Host: "vram", Score: 5},
		{Host: "throughput", Score: 0}, {Host: "violates", Score: 0},
	}
	if got := scoreRanks(ranks); !slices.Equal(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func TestGateExpiryAndStaleRelease(t *testing.T) {
	g := &gate{lease: 25 * time.Millisecond}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := g.acquire(ctx, "old"); err != nil {
		t.Fatal(err)
	}
	g.lease = time.Second
	if err := g.acquire(ctx, "next"); err != nil {
		t.Fatal(err)
	}
	g.release("old")
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.released == nil || g.uid != "next" || g.expired != 1 {
		t.Fatalf("stale release affected the next pod: uid %q, expired %d", g.uid, g.expired)
	}
	g.releaseLocked()
}
