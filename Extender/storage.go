package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/gofrs/flock"
	"k8s.io/apimachinery/pkg/types"
	_ "modernc.org/sqlite"
)

type entryState string

const (
	reserved    entryState = "reserved"
	confirmed   entryState = "confirmed"
	needsReview entryState = "needs_review"
	released    entryState = "released"
)

type ledgerEntry struct {
	UID             types.UID
	Name            string
	Namespace       string
	Model           string
	Context         int
	Node            string
	VRAM            int
	GPUSlots        int64
	Profile         string
	State           entryState
	Created         time.Time
	UnresolvedSince time.Time
	LastError       string
	ManualHold      bool
}

type ledgerStore struct {
	db   *sql.DB
	lock *flock.Flock
}

// initLedger is an explicit first-install operation. A normal start never creates
// a missing database. Keep its lock file on the same persistent volume.
func openLedger(path, identity string, initialize bool) (*ledgerStore, error) {
	if identity == "" {
		return nil, fmt.Errorf("ledger identity is required")
	}
	absolute, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	lock := flock.New(absolute + ".lock")
	acquired, err := lock.TryLock()
	if err != nil {
		return nil, err
	}
	if !acquired {
		return nil, fmt.Errorf("another process owns ledger %s", absolute)
	}
	success := false
	defer func() {
		if !success {
			_ = lock.Close()
		}
	}()
	if initialize {
		file, err := os.OpenFile(absolute, os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)
		if err != nil {
			return nil, fmt.Errorf("initialize ledger: %w", err)
		}
		if err := file.Close(); err != nil {
			return nil, err
		}
	} else {
		if _, err := os.Stat(absolute); err != nil {
			return nil, fmt.Errorf("existing ledger required: %w", err)
		}
	}
	uriPath := filepath.ToSlash(absolute)
	if !strings.HasPrefix(uriPath, "/") {
		uriPath = "/" + uriPath
	}
	location := url.URL{Scheme: "file", Path: uriPath}
	db, err := sql.Open("sqlite", location.String()+"?mode=rw")
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	opened := false
	defer func() {
		if !opened {
			_ = db.Close()
		}
	}()
	for _, pragma := range []string{"PRAGMA busy_timeout=5000", "PRAGMA synchronous=FULL", "PRAGMA journal_mode=DELETE"} {
		if _, err := db.Exec(pragma); err != nil {
			return nil, err
		}
	}
	if initialize {
		tx, err := db.Begin()
		if err != nil {
			return nil, err
		}
		defer tx.Rollback()
		for _, statement := range []string{
			"CREATE TABLE metadata (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL, version INTEGER NOT NULL)",
			"CREATE TABLE entries (uid TEXT PRIMARY KEY, payload TEXT NOT NULL)",
			"CREATE TABLE history (id INTEGER PRIMARY KEY, uid TEXT NOT NULL, time TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, payload TEXT NOT NULL)",
		} {
			if _, err := tx.Exec(statement); err != nil {
				return nil, err
			}
		}
		if _, err := tx.Exec("INSERT INTO metadata VALUES (1, ?, 1)", identity); err != nil {
			return nil, err
		}
		if err := tx.Commit(); err != nil {
			return nil, err
		}
	}
	var actual string
	var version int
	if err := db.QueryRow("SELECT identity, version FROM metadata WHERE id=1").Scan(&actual, &version); err != nil {
		return nil, err
	}
	if actual != identity || version != 1 {
		return nil, fmt.Errorf("ledger identity or format mismatch")
	}
	var integrity string
	if err := db.QueryRow("PRAGMA quick_check").Scan(&integrity); err != nil {
		return nil, err
	}
	if integrity != "ok" {
		return nil, fmt.Errorf("ledger integrity check: %s", integrity)
	}
	success, opened = true, true
	return &ledgerStore{db, lock}, nil
}

func (s *ledgerStore) close() error {
	err := s.db.Close()
	lockError := s.lock.Close()
	if err != nil {
		return err
	}
	return lockError
}

func (s *ledgerStore) load() ([]ledgerEntry, error) {
	rows, err := s.db.Query("SELECT uid, payload FROM entries")
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var entries []ledgerEntry
	for rows.Next() {
		var uid, data string
		if err := rows.Scan(&uid, &data); err != nil {
			return nil, err
		}
		var entry ledgerEntry
		if err := json.Unmarshal([]byte(data), &entry); err != nil {
			return nil, err
		}
		if string(entry.UID) != uid || entry.UID == "" || entry.Node == "" ||
			entry.Namespace == "" || entry.Name == "" || kvKiB[entry.Model] == 0 ||
			entry.Context <= 0 || entry.VRAM <= 0 || entry.Profile == "" ||
			entry.GPUSlots < 0 ||
			entry.Created.IsZero() ||
			(entry.State != reserved && entry.State != confirmed && entry.State != needsReview && entry.State != released) {
			return nil, fmt.Errorf("invalid ledger entry %q", uid)
		}
		entries = append(entries, entry)
	}
	return entries, rows.Err()
}

func (s *ledgerStore) save(ctx context.Context, entry ledgerEntry, actor, reason string) error {
	data, err := json.Marshal(entry)
	if err != nil {
		return err
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err := tx.ExecContext(ctx, "INSERT INTO entries(uid,payload) VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET payload=excluded.payload",
		string(entry.UID), string(data)); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, "INSERT INTO history(uid,time,actor,reason,payload) VALUES(?,?,?,?,?)",
		string(entry.UID), time.Now().UTC().Format(time.RFC3339Nano), actor, reason, string(data)); err != nil {
		return err
	}
	return tx.Commit()
}
