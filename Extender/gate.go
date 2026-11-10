package main

import (
	"context"
	"sync"
	"time"

	"k8s.io/apimachinery/pkg/types"
)

type gate struct {
	mu       sync.Mutex
	uid      types.UID
	timer    *time.Timer
	released chan struct{}
	expired  uint64
	lease    time.Duration
}

func (g *gate) acquire(ctx context.Context, uid types.UID) error {
	for {
		g.mu.Lock()
		if err := ctx.Err(); err != nil {
			g.mu.Unlock()
			return err
		}
		if g.released == nil {
			done := make(chan struct{})
			g.uid, g.released = uid, done
			g.timer = time.AfterFunc(g.lease, func() {
				g.mu.Lock()
				defer g.mu.Unlock()
				if g.released == done {
					g.expired++
					g.releaseLocked()
				}
			})
			g.mu.Unlock()
			return nil
		}
		if g.uid == uid {
			g.mu.Unlock()
			return nil
		}
		done := g.released
		g.mu.Unlock()
		select {
		case <-done:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

func (g *gate) release(uid types.UID) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.released != nil && g.uid == uid {
		g.releaseLocked()
	}
}

func (g *gate) releaseLocked() {
	g.timer.Stop()
	close(g.released)
	g.released = nil
}
