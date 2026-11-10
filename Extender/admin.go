package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"

	v1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
)

// Administrative mutations deliberately require the runtime process to stop and
// release the same-volume file lock. No unauthenticated HTTP release API exists.
func manageLedger(ctx context.Context, store *ledgerStore, entries []ledgerEntry, o options,
	get func(context.Context, string, string) (*v1.Pod, error)) error {
	if o.list {
		return json.NewEncoder(os.Stdout).Encode(entries)
	}
	if strings.TrimSpace(o.actor) == "" {
		return fmt.Errorf("operator --actor is required")
	}
	uid := o.reviewUID
	if o.releaseUID != "" {
		uid = o.releaseUID
	}
	for _, entry := range entries {
		if string(entry.UID) != uid {
			continue
		}
		if entry.State == released {
			return fmt.Errorf("UID is already released")
		}
		if o.reviewUID != "" {
			entry.ManualHold, entry.State = true, needsReview
			entry.LastError = "operator hold"
			if entry.UnresolvedSince.IsZero() {
				entry.UnresolvedSince = time.Now().UTC()
			}
			return store.save(ctx, entry, o.actor, "operator blocked scheduler Bind before manual review")
		}
		if !entry.ManualHold {
			return fmt.Errorf("place UID on --review-uid hold before release")
		}
		if strings.TrimSpace(o.evidence) == "" {
			return fmt.Errorf("--termination-evidence is required")
		}
		pod, err := get(ctx, entry.Namespace, entry.Name)
		if err != nil && !apierrors.IsNotFound(err) {
			return fmt.Errorf("release API check failed: %w", err)
		}
		if err == nil && pod.UID == entry.UID {
			return fmt.Errorf("original UID still exists; verify/delete that UID before manual release")
		}
		entry.State = released
		entry.LastError = ""
		return store.save(ctx, entry, o.actor, "operator verified deletion and runtime termination: "+o.evidence)
	}
	return fmt.Errorf("UID %s is not in the ledger", uid)
}
