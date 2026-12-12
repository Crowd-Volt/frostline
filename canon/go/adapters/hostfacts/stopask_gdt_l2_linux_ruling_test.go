//go:build linux && rootruling

package hostfacts

import (
	"bufio"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// gdtL2Records is a StopRecords whose device record can be replaced while a stop runs.
type gdtL2Records struct {
	inner StopRecords
	mu    sync.Mutex
	raw   []byte
}

func (r *gdtL2Records) OfDevice(ctx context.Context, device string) ([]byte, bool, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.raw != nil {
		return r.raw, true, nil
	}
	return r.inner.OfDevice(ctx, device)
}

func (r *gdtL2Records) ForegroundLive(ctx context.Context) (bool, error) {
	return r.inner.ForegroundLive(ctx)
}

func (r *gdtL2Records) replace(raw []byte) {
	r.mu.Lock()
	r.raw = raw
	r.mu.Unlock()
}

// gdtL2Holder holds slot's lock with an untagged record; trap makes it ignore SIGTERM and touch marker when one comes.
func gdtL2Holder(t *testing.T, slots, slot, marker string) *exec.Cmd {
	t.Helper()
	script := "import fcntl,signal,sys,time\nf=open(sys.argv[1],'w')\nfcntl.flock(f,fcntl.LOCK_EX)\n"
	if marker != "" {
		script += "signal.signal(signal.SIGTERM,lambda *a: open(sys.argv[2],'w').close())\n"
	}
	script += "print('held',flush=True)\nwhile True: time.sleep(1)"
	cmd := exec.CommandContext(t.Context(), "python3", "-c", script, filepath.Join(slots, slot+".lock"), marker) //nolint:gosec // the test's own holder
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = cmd.Start(); err != nil {
		t.Skipf("cannot start a holder: %v", err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	if line, _ := bufio.NewReader(out).ReadString('\n'); !strings.HasPrefix(line, "held") {
		t.Fatalf("the holder said %q", line)
	}
	raw, err := json.Marshal(map[string]any{"pid": cmd.Process.Pid, "start": startTicks(cmd.Process.Pid), "program": "xcodebuild"})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(slots, slot+".json"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
	return cmd
}

// RULING L2-d: Go checks "the device runs this session" once, on Ask's entry; Python re-read the record for every untagged slot
// (REVIEW F6), so an exec of a session that replaced this one during the stop's waits is ended by Go and left alone by Python.
func TestAnUntaggedExecSlotIsLeftAloneOnceTheDeviceRunsAnotherSession(t *testing.T) {
	b, s := askBox(t)
	records := &gdtL2Records{inner: b}
	s.Records = records
	slots := filepath.Join(b.d1(), "exec-slots")
	if err := os.Mkdir(slots, 0o700); err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(t.TempDir(), "got-term")
	gdtL2Holder(t, slots, "0", marker) // ignores SIGTERM: the stop waits on it for the grace
	newer := gdtL2Holder(t, slots, "1", "")
	type answer struct {
		execs string
		err   error
	}
	done := make(chan answer, 1)
	go func() {
		got, err := gdtL2Ask(t, s, "s1")
		done <- answer{string(got.ExecsStopped), err}
	}()
	deadline := time.Now().Add(10 * time.Second)
	for {
		if _, err := os.Stat(marker); err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("slot 0's holder never got SIGTERM")
		}
		time.Sleep(5 * time.Millisecond)
	}
	// while slot 0 is waited on, the device's session is replaced by another
	records.replace([]byte(`{"id": "s2", "state": "ready"}`))
	got := <-done
	if got.err != nil {
		t.Fatal(got.err)
	}
	if !slotHeld(filepath.Join(slots, "1.lock")) {
		t.Fatalf("slot 1's exec was ended after the device ran another session: %s (pid %s)", got.execs, strconv.Itoa(newer.Process.Pid))
	}
}
