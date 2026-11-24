package sqlite_test

import (
	"context"
	"errors"
	"os"
	osexec "os/exec"
	"path/filepath"
	"syscall"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

func boot(id string) sqlite.Options {
	return sqlite.Options{BootID: func(context.Context) (string, error) { return id, nil }}
}

func TestBootChangeEndsSessionsAndRejectsPendingIntents(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, boot("before"))
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatalf("seed session: %v, %v", ok, err)
	}
	first, second := op(), op()
	second.RequestID = "injected"
	for _, operation := range []request.Operation{first, second} {
		if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: operation}); !ok || err != nil {
			t.Fatalf("seed intent: %v, %v", ok, err)
		}
	}
	if ok, err := store.CompareAndSwapOperation(ctx, request.IntentRecordedState{Op: second},
		request.InjectedState{Op: second}); !ok || err != nil {
		t.Fatalf("seed injected: %v, %v", ok, err)
	}

	rebooted := open(t, path, boot("after"))
	sameBoot := open(t, path, boot("after"))
	for _, candidate := range []*sqlite.Store{rebooted, sameBoot} {
		live, found, err := candidate.Load(ctx, snap.Session.DeviceID)
		if err != nil || !found || live.Phase != model.PhaseEnded ||
			live.Session != snap.Session || live.Revision != snap.Revision+1 {
			t.Fatalf("reopened session: %+v, %v, %v", live, found, err)
		}
		pending, err := candidate.PendingOperations(ctx)
		if err != nil || len(pending) != 0 {
			t.Fatalf("pending after reboot: %v, %v", pending, err)
		}
		for _, operation := range []request.Operation{first, second} {
			state, found, err := candidate.Operation(ctx, ports.KeyOf(&operation))
			refused, ok := state.(request.RejectedState)
			if err != nil || !found || !ok || refused.Error.Code != model.CodeStaleSession {
				t.Fatalf("reopened intent: %+v, %v, %v", state, found, err)
			}
		}
	}
}

func TestIntentSurvivesProcessCrash(t *testing.T) {
	const child = "FROSTLINE_JOURNAL_CRASH_DB"
	if path := os.Getenv(child); path != "" {
		store := open(t, path, boot("same"))
		snap := domaintest.Snapshot()
		if ok, err := store.CompareAndSwap(t.Context(), nil, &snap); !ok || err != nil {
			t.Fatalf("seed session: %v, %v", ok, err)
		}
		if ok, err := store.CompareAndSwapOperation(t.Context(), nil, request.IntentRecordedState{Op: op()}); !ok || err != nil {
			t.Fatalf("commit intent: %v, %v", ok, err)
		}
		// Die before injection, store cleanup or a graceful checkpoint.
		if err := syscall.Kill(os.Getpid(), syscall.SIGKILL); err != nil {
			t.Fatal(err)
		}
		t.Fatal("SIGKILL returned control")
	}
	path := filepath.Join(t.TempDir(), "state.sqlite")
	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	cmd := osexec.CommandContext(t.Context(), binary, "-test.run=^TestIntentSurvivesProcessCrash$") //nolint:gosec // this test binary
	cmd.Env = append(os.Environ(), child+"="+path)
	out, err := cmd.CombinedOutput()
	var died *osexec.ExitError
	if !errors.As(err, &died) {
		t.Fatalf("child exit: %v, %s", err, out)
	}
	status, ok := died.Sys().(syscall.WaitStatus)
	if !ok || status.Signal() != syscall.SIGKILL {
		t.Fatalf("child did not die by SIGKILL: %v, %s", err, out)
	}
	store := open(t, path, boot("same"))
	operation := op()
	state, found, err := store.Operation(t.Context(), ports.KeyOf(&operation))
	if err != nil || !found || state != (request.IntentRecordedState{Op: operation}) {
		t.Fatalf("reopened intent: %+v, %v, %v", state, found, err)
	}
}
