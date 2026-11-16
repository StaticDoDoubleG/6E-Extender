package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	v1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	ext "k8s.io/kube-scheduler/extender/v1"
)

// Exercise the production client-go List/Watch/Get/Bind paths with a real
// SQLite file and HTTP server. The fake API intentionally omits watch events:
// startup lists and direct reconciliation must still restore the ledger.
func TestServerLifecycleWithAPIAndPersistentLedger(t *testing.T) {
	var mu sync.Mutex
	actual := testPod()
	actual.TypeMeta = metav1.TypeMeta{Kind: "Pod", APIVersion: "v1"}
	node := &v1.Node{ObjectMeta: metav1.ObjectMeta{Name: "fast", Labels: map[string]string{
		"nvidia.com/gpu.product": "NVIDIA-GeForce-RTX-3070-SHARED",
		"nvidia.com/gpu.memory":  "3000",
	}}}
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("watch") == "true" {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusOK)
			w.(http.Flusher).Flush()
			<-r.Context().Done()
			return
		}
		mu.Lock()
		defer mu.Unlock()
		switch r.URL.Path {
		case "/api/v1/nodes":
			jsonResponse(w, &v1.NodeList{TypeMeta: metav1.TypeMeta{Kind: "NodeList", APIVersion: "v1"}, ListMeta: metav1.ListMeta{ResourceVersion: "1"}, Items: []v1.Node{*node}})
		case "/api/v1/namespaces/exp/pods":
			list := &v1.PodList{TypeMeta: metav1.TypeMeta{Kind: "PodList", APIVersion: "v1"}, ListMeta: metav1.ListMeta{ResourceVersion: "1"}}
			if actual != nil {
				list.Items = []v1.Pod{*actual}
			}
			jsonResponse(w, list)
		case "/api/v1/namespaces/exp/pods/new":
			if actual == nil {
				w.WriteHeader(http.StatusNotFound)
				jsonResponse(w, &metav1.Status{Status: "Failure", Reason: metav1.StatusReasonNotFound, Code: 404})
			} else {
				jsonResponse(w, actual)
			}
		case "/api/v1/namespaces/exp/pods/new/binding":
			var b v1.Binding
			if err := json.NewDecoder(r.Body).Decode(&b); err != nil {
				t.Error(err)
			}
			if actual == nil || actual.UID != b.UID || actual.Spec.NodeName != "" {
				w.WriteHeader(http.StatusConflict)
				jsonResponse(w, &metav1.Status{Status: "Failure", Reason: metav1.StatusReasonConflict, Code: 409})
				return
			}
			actual = actual.DeepCopy()
			actual.Spec.NodeName = b.Target.Name
			jsonResponse(w, &metav1.Status{Status: "Success"})
		default:
			http.Error(w, r.URL.Path, http.StatusNotFound)
		}
	}))
	defer api.Close()
	dir := t.TempDir()
	kubeconfig := filepath.Join(dir, "kubeconfig")
	config := fmt.Sprintf("apiVersion: v1\nkind: Config\nclusters:\n- name: test\n  cluster:\n    server: %s\ncontexts:\n- name: test\n  context:\n    cluster: test\n    user: test\ncurrent-context: test\nusers:\n- name: test\n  user: {}\n", api.URL)
	if err := os.WriteFile(kubeconfig, []byte(config), 0600); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "ledger.db")
	store, err := openLedger(path, "integration-test", true)
	if err != nil {
		t.Fatal(err)
	}
	if err := store.close(); err != nil {
		t.Fatal(err)
	}
	profile, err := filepath.Abs("../Contracts/sample_profile.json")
	if err != nil {
		t.Fatal(err)
	}

	start := func() (string, func()) {
		t.Helper()
		listener, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		address := listener.Addr().String()
		_ = listener.Close()
		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan error, 1)
		go func() {
			done <- execute(ctx, options{
				profile: profile, address: address, kubeconfig: kubeconfig, namespace: "exp",
				ledgerPath: path, ledgerID: "integration-test",
				recheckEvery: 30 * time.Second, warnAfter: time.Minute,
			})
		}()
		stopped := false
		stop := func() {
			if stopped {
				return
			}
			stopped = true
			cancel()
			select {
			case err := <-done:
				if err != nil {
					t.Error(err)
				}
			case <-time.After(10 * time.Second):
				t.Error("server failed to stop")
			}
		}
		t.Cleanup(stop)
		base := "http://" + address
		client := &http.Client{Timeout: time.Second}
		deadline := time.Now().Add(10 * time.Second)
		for time.Now().Before(deadline) {
			response, err := client.Get(base + "/healthz")
			if err == nil {
				_ = response.Body.Close()
				if response.StatusCode == http.StatusOK {
					return base, stop
				}
			}
			time.Sleep(20 * time.Millisecond)
		}
		stop()
		t.Fatal("server did not become ready")
		return "", stop
	}
	base, stop := start()
	args := bindingFor(testPod(), "fast")
	data, _ := json.Marshal(args)
	response, err := http.Post(base+"/p2/bind", "application/json", bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	var bound ext.ExtenderBindingResult
	if err := json.NewDecoder(response.Body).Decode(&bound); err != nil {
		t.Fatal(err)
	}
	response.Body.Close()
	if bound.Error != "" {
		t.Fatal(bound.Error)
	}
	stop()

	// Force-delete the API object with no termination event, then restart.
	mu.Lock()
	actual = nil
	mu.Unlock()
	_, stop = start()
	stop()
	store, err = openLedger(path, "integration-test", false)
	if err != nil {
		t.Fatal(err)
	}
	defer store.close()
	entries, err := store.load()
	if err != nil || len(entries) != 1 || entries[0].State != needsReview || entries[0].VRAM != 2244 {
		t.Fatalf("orphan missing after real server restart: %+v %v", entries, err)
	}
}
