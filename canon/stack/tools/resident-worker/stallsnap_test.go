package main

import (
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func TestStallsnapRelaunchControlFifoDoesNotBlock(t *testing.T) {
	// #1219 review B3: ctl is derived from caller-written timeline.jsonl; a FIFO planted there must fail open(2)
	// immediately (O_DIRECTORY|O_NONBLOCK) instead of blocking the stallsnap loop forever.
	root := t.TempDir()
	app := filepath.Join(root, "demoapp-launch", "r", "20261122T000000Z-fifo")
	if err := os.MkdirAll(app, 0o755); err != nil {
		t.Fatal(err)
	}
	ctlParent := filepath.Join(root, "control")
	if err := os.MkdirAll(ctlParent, 0o755); err != nil {
		t.Fatal(err)
	}
	ctl := filepath.Join(ctlParent, filepath.Base(app))
	if err := syscall.Mkfifo(ctl, 0o600); err != nil {
		t.Fatal(err)
	}

	p := &stallPark{appDir: app, appDone: true}
	done := make(chan string, 1)
	go func() {
		done <- p.relaunchToCheck()
	}()
	select {
	case got := <-done:
		if got != "" {
			t.Fatalf("got %q, want empty", got)
		}
	case <-time.After(1 * time.Second):
		// Unblock any hung open(2) so the test process can exit cleanly.
		if f, err := os.OpenFile(ctl, os.O_WRONLY|syscall.O_NONBLOCK, 0); err == nil {
			f.Close()
		}
		t.Fatal("relaunchWithoutApp blocked on a FIFO at ctl")
	}
}
