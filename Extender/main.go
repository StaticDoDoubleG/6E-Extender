package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	v1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/fields"
	core "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/tools/cache"
	"k8s.io/client-go/tools/clientcmd"
)

type options struct {
	profile, address, kubeconfig, namespace string
	ledgerPath, ledgerID                    string
	initialize                              bool
	reviewUID, releaseUID, actor, evidence  string
	list                                    bool
	recheckEvery, warnAfter                 time.Duration
}

func execute(ctx context.Context, o options) error {
	started := time.Now()
	modes := 0
	if o.initialize {
		modes++
	}
	if o.list {
		modes++
	}
	if o.reviewUID != "" {
		modes++
	}
	if o.releaseUID != "" {
		modes++
	}
	if modes > 1 || o.namespace == "" {
		return fmt.Errorf("select one administrative operation and a nonempty namespace")
	}
	store, err := openLedger(o.ledgerPath, o.ledgerID, o.initialize)
	if err != nil {
		return err
	}
	defer store.close()
	if o.initialize {
		log.Printf("initialized ledger %s identity=%s", o.ledgerPath, o.ledgerID)
		return nil
	}
	entries, err := store.load()
	if err != nil {
		return err
	}
	if o.list || o.reviewUID != "" {
		return manageLedger(ctx, store, entries, o, nil)
	}
	rules := clientcmd.NewDefaultClientConfigLoadingRules()
	rules.ExplicitPath = o.kubeconfig
	config, err := clientcmd.NewNonInteractiveDeferredLoadingClientConfig(rules, &clientcmd.ConfigOverrides{}).ClientConfig()
	if err != nil {
		return err
	}
	// Allow placement bursts without client-side throttling of Pod GET and Bind calls.
	config.QPS = 50
	config.Burst = 100
	client, err := core.NewForConfig(config)
	if err != nil {
		return err
	}
	get := func(ctx context.Context, namespace, name string) (*v1.Pod, error) {
		return client.Pods(namespace).Get(ctx, name, metav1.GetOptions{})
	}
	if o.releaseUID != "" {
		return manageLedger(ctx, store, entries, o, get)
	}

	data, err := os.ReadFile(o.profile)
	if err != nil {
		return err
	}
	table, err := parseProfiles(data)
	if err != nil {
		return err
	}
	nodes := cache.NewSharedIndexInformer(cache.NewListWatchFromClient(client.RESTClient(), "nodes", "", fields.Everything()), &v1.Node{}, 0, nil)
	pods := cache.NewSharedIndexInformer(cache.NewListWatchFromClient(client.RESTClient(), "pods", o.namespace, fields.Everything()), &v1.Pod{}, 0, nil)
	s := newServer(table, nodes.GetStore(), pods.GetStore(), func(ctx context.Context, b *v1.Binding) error {
		return client.Pods(b.Namespace).Bind(ctx, b, metav1.CreateOptions{})
	})
	s.store, s.getPod, s.namespace = store, get, o.namespace
	s.started = started
	if o.recheckEvery <= 0 || o.warnAfter <= 0 {
		return fmt.Errorf("recheck and warning intervals must be positive")
	}
	s.recheckEvery, s.warnAfter = o.recheckEvery, o.warnAfter
	for _, entry := range entries {
		if entry.Namespace != o.namespace {
			return fmt.Errorf("ledger belongs to another experiment namespace")
		}
		if entry.State != released && entry.Profile != table.version() {
			return fmt.Errorf("active ledger profile differs from input; restore the recorded profile before recovery")
		}
		s.ledger[entry.UID] = entry
	}
	handler, err := pods.AddEventHandler(cache.ResourceEventHandlerFuncs{
		AddFunc:    func(obj any) { s.observePod(obj.(*v1.Pod)) },
		UpdateFunc: func(_, obj any) { s.observePod(obj.(*v1.Pod)) },
		DeleteFunc: func(obj any) {
			if tombstone, ok := obj.(cache.DeletedFinalStateUnknown); ok {
				obj = tombstone.Obj
			}
			if pod, ok := obj.(*v1.Pod); ok {
				s.deletePod(pod)
			}
		},
	})
	if err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	httpServer := &http.Server{
		Addr: o.address, Handler: s.routes(), ReadHeaderTimeout: 5 * time.Second,
		BaseContext: func(net.Listener) context.Context { return ctx },
	}
	httpError := make(chan error, 1)
	go func() { httpError <- httpServer.ListenAndServe() }()
	defer func() {
		s.ready.Store(false)
		cancel()
		shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = httpServer.Shutdown(shutdown)
		_ = httpServer.Close()
	}()
	recoveryWarning := time.AfterFunc(o.warnAfter, func() {
		log.Printf("initial ledger recovery has not completed after %s; new placements remain blocked", o.warnAfter)
	})
	defer recoveryWarning.Stop()
	// Node metadata must be ready before importing assigned pods.
	go nodes.Run(ctx.Done())
	if !cache.WaitForCacheSync(ctx.Done(), nodes.HasSynced) {
		return fmt.Errorf("node cache did not sync")
	}
	go pods.Run(ctx.Done())
	if !cache.WaitForCacheSync(ctx.Done(), pods.HasSynced, handler.HasSynced) {
		return fmt.Errorf("pod cache did not sync")
	}
	if err := s.recover(ctx); err != nil {
		return err
	}
	recoveryWarning.Stop()
	s.recoveryDuration.Store(time.Since(s.started).Nanoseconds())

	go s.watchProfile(ctx, o.profile, data)
	go s.runRecovery(ctx)
	log.Printf("extender ready on %s", o.address)
	select {
	case err := <-httpError:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case <-ctx.Done():
	}
	return nil
}

func main() {
	var o options
	flag.StringVar(&o.profile, "profile", "../Contracts/sample_profile.json", "profile JSON file")
	flag.StringVar(&o.address, "listen", ":8080", "HTTP listen address")
	flag.StringVar(&o.kubeconfig, "kubeconfig", "", "optional kubeconfig file")
	flag.StringVar(&o.namespace, "namespace", "exp", "experiment namespace")
	flag.StringVar(&o.ledgerPath, "ledger", "ledger.db", "existing SQLite ledger file")
	flag.StringVar(&o.ledgerID, "ledger-id", "", "required expected ledger identity")
	flag.BoolVar(&o.initialize, "init-ledger", false, "explicitly create a new ledger and exit")
	flag.BoolVar(&o.list, "list-ledger", false, "list durable records offline and exit")
	flag.StringVar(&o.reviewUID, "review-uid", "", "place a UID on durable operator hold offline")
	flag.StringVar(&o.releaseUID, "release-uid", "", "release a held UID offline after deletion and runtime verification")
	flag.StringVar(&o.actor, "actor", "", "operator identity for audit")
	flag.StringVar(&o.evidence, "termination-evidence", "", "operator evidence of runtime termination")
	flag.DurationVar(&o.recheckEvery, "recheck-interval", 30*time.Second, "unresolved API recheck interval")
	flag.DurationVar(&o.warnAfter, "warn-after", 60*time.Second, "unresolved warning threshold")
	flag.Parse()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := execute(ctx, o); err != nil {
		log.Fatal(err)
	}
}
