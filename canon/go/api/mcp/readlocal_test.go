//go:build linux

package mcp

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func TestReadLocalReadsOnlyARegularFileNotALink(t *testing.T) {
	dir := t.TempDir()
	plain := filepath.Join(dir, "real.ts")
	if err := os.WriteFile(plain, []byte("return 1"), 0o600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(dir, "x.ts")
	if err := os.Symlink(plain, link); err != nil {
		t.Fatal(err)
	}
	fifo := filepath.Join(dir, "pipe.ts")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}

	if data, err := readLocal(plain, 1024); err != nil || string(data) != "return 1" {
		t.Fatalf("regular file: %q, %v", data, err)
	}
	var notRegular *notRegularError
	if _, err := readLocal(link, 1024); !errors.As(err, &notRegular) {
		t.Fatalf("symlink: %v", err)
	}
	done := make(chan error, 1)
	go func() { _, err := readLocal(fifo, 1024); done <- err }()
	select {
	case err := <-done:
		if !errors.As(err, &notRegular) {
			t.Fatalf("fifo: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a fifo blocked the read")
	}
}
