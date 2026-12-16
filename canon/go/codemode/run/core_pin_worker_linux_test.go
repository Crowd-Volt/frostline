//go:build linux

package run

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// test_goru_worker_pin: the verified descriptor is the file whose digest matched, whatever later replaces the path; a
// substituted worker and a pin that is a link are refused.

func hdWritePinned(t *testing.T, path string, body []byte) {
	t.Helper()
	written := os.WriteFile(path, body, 0o700) // #nosec G306 -- an executable test file
	if written != nil {
		t.Fatal(written)
	}
	sum := sha256.Sum256(body)
	if err := os.WriteFile(path+".sha256", []byte(hex.EncodeToString(sum[:])), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestPinReplacementIsRefusedAndTheVerifiedDescriptorStaysPinned(t *testing.T) {
	dir := t.TempDir()
	goru := filepath.Join(dir, "frostline-goru")
	trusted := []byte("trusted worker")
	hdWritePinned(t, goru, trusted)
	file, err := verified(goru)
	if err != nil {
		t.Fatalf("the pinned worker was refused: %v", err)
	}
	defer func() { _ = file.Close() }()
	replacement := filepath.Join(dir, "replacement")
	err = os.WriteFile(replacement, []byte("replacement"), 0o700) // #nosec G306 -- an executable test file
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Rename(replacement, goru); err != nil {
		t.Fatal(err)
	}
	got := make([]byte, len(trusted))
	if _, err = file.ReadAt(got, 0); err != nil || !bytes.Equal(got, trusted) {
		t.Fatalf("the verified descriptor reads %q (%v), want the trusted worker", got, err)
	}
	if again, err := verified(goru); err == nil || !strings.Contains(err.Error(), "digest does not match") {
		if again != nil {
			_ = again.Close()
		}
		t.Fatalf("a substituted worker: %v", err)
	}
}

func TestPinThatIsASymlinkIsRefused(t *testing.T) {
	dir := t.TempDir()
	goru := filepath.Join(dir, "frostline-goru")
	hdWritePinned(t, goru, []byte("worker"))
	elsewhere := filepath.Join(dir, "pin-elsewhere")
	if err := os.Rename(goru+".sha256", elsewhere); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, goru+".sha256"); err != nil {
		t.Fatal(err)
	}
	if file, err := verified(goru); err == nil || !strings.Contains(err.Error(), "pin is unavailable") {
		if file != nil {
			_ = file.Close()
		}
		t.Fatalf("followed a symlinked pin: %v", err)
	}
}
