package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/labstop"
)

// treeStore is the account core's `_session` verb over one solo record, served on this account's core socket.
type treeStore struct {
	doc string
	mu  sync.Mutex
}

func (f *treeStore) record() string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.doc
}

func (f *treeStore) answer(call *wire.Call) wire.Exit {
	f.mu.Lock()
	defer f.mu.Unlock()
	var args map[string]string
	if json.Unmarshal(call.Args, &args) != nil || args["device"] != "@solo" {
		return wire.Exit{Result: json.RawMessage(`{"doc":null}`)}
	}
	switch args["action"] {
	case "get":
		if f.doc == "" {
			return wire.Exit{Result: json.RawMessage(`{"doc":null}`)}
		}
		return wire.Exit{Result: json.RawMessage(`{"doc":` + f.doc + `}`)}
	case "merge":
		stored, patch := map[string]any{}, map[string]any{}
		var fields []string
		if json.Unmarshal([]byte(f.doc), &stored) != nil || json.Unmarshal([]byte(args["doc"]), &patch) != nil ||
			json.Unmarshal([]byte(args["fields"]), &fields) != nil || stored["id"] != patch["id"] {
			return wire.Exit{Result: json.RawMessage(`{"wrote":false}`)}
		}
		for _, k := range fields {
			stored[k] = patch[k]
		}
		merged, _ := json.Marshal(stored)
		f.doc = string(merged)
		return wire.Exit{Result: json.RawMessage(`{"wrote":true}`)}
	}
	return wire.Exit{Result: json.RawMessage(`{"doc":null}`)}
}

func (f *treeStore) serve(t *testing.T) {
	t.Helper()
	dir, err := os.MkdirTemp("", "ts") // a short path: a socket's name has 108 bytes
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	if merr := os.Mkdir(filepath.Join(dir, "frostline"), 0o700); merr != nil {
		t.Fatal(merr)
	}
	t.Setenv("XDG_RUNTIME_DIR", dir)
	var lc net.ListenConfig
	ln, err := lc.Listen(context.Background(), "unix", filepath.Join(dir, "frostline", "core.sock"))
	if err != nil {
		t.Fatal(err)
	}
	if ul, ok := ln.(*net.UnixListener); !ok || local.PassSenders(ul) != nil {
		t.Fatal("cannot pass senders on the fake core's listener")
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for {
			c, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			unix, _ := c.(*net.UnixConn)
			conn, cerr := wire.NewServerConn(unix, time.Now().Add(10*time.Second))
			if cerr != nil {
				_ = c.Close()
				continue
			}
			if frame, _, rerr := conn.Recv(); rerr == nil {
				if call, ok := frame.(wire.Call); ok {
					_ = conn.Send(f.answer(&call))
				}
			}
			_ = unix.SetReadDeadline(time.Now().Add(5 * time.Second))
			_, _ = io.Copy(io.Discard, unix)
			_ = conn.Close()
		}
	}()
	t.Cleanup(func() { _ = ln.Close(); <-done })
}

// The entry as the core wires it (treeDown: the Stopper on the tree's state, no kit custody, no background build): a live
// session of the tree is asked to stop through its stop file, its supervisor's exit is waited for, and the record ends;
// an ended one is reaped; and a session that is not the tree's is left alone.
func TestTheTreesStopAsTheCoreWiresIt(t *testing.T) {
	state := t.TempDir()
	runs := filepath.Join(state, "tree", "stack", "runs")
	if err := os.MkdirAll(filepath.Join(runs, "s1"), 0o750); err != nil {
		t.Fatal(err)
	}
	stopFile := filepath.Join(state, "frostline-agent", "stop-s1")
	if err := os.MkdirAll(filepath.Dir(stopFile), 0o700); err != nil {
		t.Fatal(err)
	}
	// a background build paused in the tree's state, whose hold is over: the tree's stop leaves it as it is
	frozen := filepath.Join(state, "frostline-agent", "bgcache.frozen")
	if err := os.WriteFile(frozen, []byte(`{"unit":"frostline-l3c-test-none.service","since":1,"hold_until":2}`), 0o600); err != nil {
		t.Fatal(err)
	}
	// the tree's supervisor: it ends when its stop file appears, as frostline_core's supervisor does
	sup := exec.CommandContext(t.Context(), "bash", "-c", `while [ ! -e "$0" ]; do sleep 0.05; done`, stopFile, "frostline.py", "_supervise", "s1") //nolint:gosec // the test's own fixture
	if err := sup.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan struct{})
	go func() { _ = sup.Wait(); close(exited) }()
	t.Cleanup(func() { _ = sup.Process.Kill(); <-exited })
	boot, _ := os.ReadFile("/proc/sys/kernel/random/boot_id")
	live, _ := json.Marshal(map[string]any{"id": "s1", "state": "ready", "run": filepath.Join(runs, "s1"), "supervisor_pid": sup.Process.Pid,
		"supervisor_t": float64(time.Now().Unix()) - 1, "t_up": float64(time.Now().Unix()) - 1, "boot_id": strings.TrimSpace(string(boot))})
	store := &treeStore{doc: string(live)}
	store.serve(t)

	stop := func(args ...string) (int, map[string]any) {
		var out bytes.Buffer
		code := labstop.Main(t.Context(), append([]string{"--state", state, "--runs", runs, "--timeout", "20"}, args...), &out, treeDown)
		var answer map[string]any
		if err := json.Unmarshal(out.Bytes(), &answer); err != nil {
			t.Fatalf("not one object: %q", out.String())
		}
		return code, answer
	}
	if code, answer := stop("--session", "s0"); code != 0 || answer["already"] != true {
		t.Fatalf("another session: %d %v", code, answer)
	}
	_, answer := stop("--session", "s1")
	select {
	case <-exited:
	case <-time.After(10 * time.Second):
		t.Fatalf("the supervisor was not asked to stop: %v", answer)
	}
	var rec map[string]any
	if err := json.Unmarshal([]byte(store.record()), &rec); err != nil {
		t.Fatal(err)
	}
	// the fake supervisor ends without writing its record's end, as a killed one: the stop ends it as failed
	if answer["session"] != "s1" || answer["teardown"] != "complete" || rec["state"] != "failed" || rec["ended"] == nil || rec["stop_by"] == nil {
		t.Fatalf("stop: %v; record %v", answer, rec)
	}
	if code, again := stop(); code != 0 || again["already"] != true || again["teardown"] != "already-stopped" {
		t.Fatalf("the ended session's reap: %d %v", code, again)
	}
	if _, err := os.Stat(frozen); err != nil {
		t.Fatalf("the paused build was touched: %v", err)
	}
}
