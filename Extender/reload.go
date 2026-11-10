package main

import (
	"bytes"
	"context"
	"log"
	"os"
	"time"
)

func (s *server) watchProfile(ctx context.Context, path string, previous []byte) {
	ticker := time.NewTicker(2 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			data, err := os.ReadFile(path)
			if err != nil || bytes.Equal(previous, data) {
				continue
			}
			table, err := parseProfiles(data)
			if err != nil {
				log.Printf("profile update rejected: %v", err)
				previous = data
				continue
			}
			s.gate.mu.Lock()
			s.mu.Lock()
			if s.activeCountLocked() == 0 && s.gate.released == nil && len(s.inFlight) == 0 && s.failure == nil {
				s.table.Store(&table)
				previous = data
				log.Printf("profile updated from %s", path)
			}
			s.mu.Unlock()
			s.gate.mu.Unlock()
		}
	}
}
