//go:build linux

package codemode

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

// A session's runs read the kit's capabilities once: an unchanged kit reuses them, and a changed core record (its size and
// modification time put back) is read again.
func TestKitCapabilitiesAreReadOncePerKitVersion(t *testing.T) {
	was := settledFor
	settledFor = 0
	defer func() { settledFor = was }()
	kit := t.TempDir()
	record := filepath.Join(kit, "core-record.json")
	body := []byte(`{"capabilities":["network-tape","kqchan-eof-exit"]}`)
	if err := os.WriteFile(record, body, 0o600); err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256(body)
	if err := os.MkdirAll(filepath.Join(kit, "stack"), 0o700); err != nil {
		t.Fatal(err)
	}
	pointer := `{"core":{"path":"` + record + `","sha256":"` + hex.EncodeToString(digest[:]) + `"}}`
	if err := os.WriteFile(filepath.Join(kit, "stack", "core.json"), []byte(pointer), 0o600); err != nil {
		t.Fatal(err)
	}
	want := []Capability{"network-tape", "kqchan-eof-exit"}
	base := kitReads.Load()
	for range 3 {
		if got := KitCapabilities(kit); !slices.Equal(got, want) {
			t.Fatalf("capabilities %v", got)
		}
	}
	if got := kitReads.Load() - base; got != 1 {
		t.Fatalf("three runs read the kit %d times, want once", got)
	}
	before, err := os.Stat(record)
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(20 * time.Millisecond) // past the filesystem's timestamp granularity
	if err = os.WriteFile(record, []byte(`{"capabilities":["network-tape","kqchan-eof-exiX"]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err = os.Chtimes(record, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	if got := KitCapabilities(kit); got != nil || kitReads.Load()-base != 2 {
		t.Fatalf("a rewritten record gave %v after %d reads", got, kitReads.Load()-base)
	}
}
