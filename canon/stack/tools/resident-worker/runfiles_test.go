package main

// The session's run folder is host-owned, but the worker still opens timeline.jsonl and monitor.id by the door's rules: a FIFO
// at the name is refused, never waited on, and a link at the name is not followed.

import (
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func TestRunFilesAreOpenedByTheDoor(t *testing.T) {
	for _, plant := range []string{"fifo", "link"} {
		t.Run(plant, func(t *testing.T) {
			run := t.TempDir()
			other := filepath.Join(t.TempDir(), "elsewhere")
			if err := os.WriteFile(other, []byte(`{"event": "first-ui-frame"}`+"\n"+`{"pid": 2, "ino": 3}`), 0o600); err != nil {
				t.Fatal(err)
			}
			for _, name := range []string{"timeline.jsonl", "monitor.id"} {
				p := filepath.Join(run, name)
				var err error
				if plant == "fifo" {
					err = syscall.Mkfifo(p, 0o600)
				} else {
					err = os.Symlink(other, p)
				}
				if err != nil {
					t.Fatal(err)
				}
			}
			s := &supervisor{timeline: filepath.Join(run, "timeline.jsonl"), tlOff: 10}
			if !within(3*time.Second, func() { s.tlBackToLineStart(); s.tlScan(false) }) {
				t.Fatal("the timeline reader waited on the name")
			}
			if s.tlOff != 0 {
				t.Fatalf("the timeline was read through a %s: offset %d", plant, s.tlOff)
			}
			if !within(3*time.Second, func() {
				if signalMonitor(run) {
					t.Errorf("monitor.id was read through a %s", plant)
				}
			}) {
				t.Fatal("the monitor.id reader waited on the name")
			}
		})
	}
}
