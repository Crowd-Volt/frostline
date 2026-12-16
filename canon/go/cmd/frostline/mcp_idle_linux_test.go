//go:build linux

package main

import (
	"bytes"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/session"
)

// countingFront is a front that logs every time the MCP server runs it (a keeper, or any tool call but a run, which runs in the
// server's own process): the only way the server reaches the box. A keeper exits at once, so the test leaves no process behind.
const countingFront = `#!/bin/sh
printf '%s\n' "$1 $2" >> "$CALLS"
case "$1" in _session-keep) exit 0 ;; esac
printf '%s\n' '{"ok": true}'
`

// lockedBuffer is a buffer the server writes while the test reads it.
type lockedBuffer struct {
	buf bytes.Buffer
	mu  sync.Mutex
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p) //nolint:wrapcheck // a buffer's write
}

func (b *lockedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

// idleFor is how long the test leaves the server idle.
const idleFor = 3 * time.Second

func readCallLog(t *testing.T, path string) []string {
	t.Helper()
	data, err := os.ReadFile(path) // #nosec G304 -- the test's own log
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

// waitForCalls waits until the log holds exactly want (in any order: each front is its own process).
func waitForCalls(t *testing.T, path string, want ...string) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		got := readCallLog(t, path)
		missing := false
		for _, prefix := range want {
			if !slices.ContainsFunc(got, func(line string) bool { return strings.HasPrefix(line, prefix) }) {
				missing = true
			}
		}
		if !missing && len(got) == len(want) {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("calls %q, want %q", got, want)
		}
	}
}

// An agent that opens the server and calls nothing costs nothing on the box: no keeper, no device, no call to the front, for as
// long as it stays idle; its first tool call after the idle time still reaches its run, with its keeper started first; and the
// server ends when its input closes.
func TestAnIdleMCPServerCallsNothingAndItsFirstToolCallStillWorks(t *testing.T) {
	dir := t.TempDir()
	self := filepath.Join(dir, "frostline")
	if err := os.WriteFile(self, []byte(countingFront), 0o700); err != nil { //nolint:gosec // a test executable
		t.Fatal(err)
	}
	calls := filepath.Join(dir, "calls.log")
	t.Setenv("CALLS", calls)
	t.Setenv(session.Env, "")
	t.Setenv(session.PipeEnv, "")
	t.Setenv("XDG_STATE_HOME", t.TempDir()) // the run's own locks
	state := t.TempDir()
	in, feed := io.Pipe()
	app, _, _ := mcpApp(t, state, self, "")
	stdout, stderr := &lockedBuffer{}, &lockedBuffer{}
	app.stdin, app.stdout, app.stderr = in, stdout, stderr
	served := make(chan int, 1)
	go func() { served <- app.run(t.Context(), []string{"mcp", "--name", "idle1"}) }()
	send := func(line string) {
		t.Helper()
		if _, err := io.WriteString(feed, line+"\n"); err != nil {
			t.Fatal(err)
		}
	}
	// what an agent sends as it starts, then nothing
	send(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`)
	send(`{"jsonrpc":"2.0","method":"notifications/initialized"}`)
	send(`{"jsonrpc":"2.0","id":2,"method":"tools/list"}`)
	store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(idleFor)
	if got := readCallLog(t, calls); len(got) != 0 {
		t.Fatalf("an idle server ran the front %d times in %v: %q", len(got), idleFor, got)
	}
	if record := store.Read("idle1"); record == nil || !record.Unused {
		t.Fatalf("idle session %+v", record)
	}
	select {
	case code := <-served:
		t.Fatalf("the server ended while its input was open: %d %s", code, stderr.String())
	default:
	}
	send(`{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 1"}}}`)
	for deadline := time.Now().Add(10 * time.Second); !strings.Contains(stdout.String(), `"id":3`); time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("no answer to the first tool call: %q %s", stdout.String(), stderr.String())
		}
	}
	waitForCalls(t, calls, session.KeeperCommand+" idle1")
	if !strings.Contains(stdout.String(), `\"cmd\":\"run\"`) {
		t.Fatalf("the first tool call did not reach its run: %s", stdout.String())
	}
	if err := feed.Close(); err != nil {
		t.Fatal(err)
	}
	select {
	case code := <-served:
		if code != 0 {
			t.Fatalf("serve %d %s", code, stderr.String())
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the server did not end when its input closed")
	}
	// the stub keeper exited at once, so the leaving starts the used session's keeper again: wait for it before the folder goes
	waitForCalls(t, calls, session.KeeperCommand+" idle1", session.KeeperCommand+" idle1")
	if record := store.Read("idle1"); record == nil || record.Unused || record.LeftPID != os.Getpid() {
		t.Fatalf("a used session's record %+v: its keeper ends it after its grace", record)
	}
}

// idleServer starts `frostline mcp --name NAME` on a pipe the test feeds; send writes a line, stop closes it and waits.
type idleServer struct {
	t      *testing.T
	feed   *io.PipeWriter
	stdout *lockedBuffer
	stderr *lockedBuffer
	served chan int
}

func startIdleServer(t *testing.T, state, self, name string) *idleServer {
	t.Helper()
	in, feed := io.Pipe()
	app, _, _ := mcpApp(t, state, self, "")
	server := &idleServer{t: t, feed: feed, stdout: &lockedBuffer{}, stderr: &lockedBuffer{}, served: make(chan int, 1)}
	app.stdin, app.stdout, app.stderr = in, server.stdout, server.stderr
	go func() { server.served <- app.run(t.Context(), []string{"mcp", "--name", name}) }()
	server.send(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`)
	return server
}

func (s *idleServer) send(line string) {
	s.t.Helper()
	if _, err := io.WriteString(s.feed, line+"\n"); err != nil {
		s.t.Fatal(err)
	}
}

// answer waits for the reply to request id and returns everything written so far.
func (s *idleServer) answer(id string) string {
	s.t.Helper()
	for deadline := time.Now().Add(10 * time.Second); !strings.Contains(s.stdout.String(), `"id":`+id+`,`); time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			s.t.Fatalf("no answer to %s: %q %s", id, s.stdout.String(), s.stderr.String())
		}
	}
	return s.stdout.String()
}

func (s *idleServer) stop() {
	s.t.Helper()
	_ = s.feed.Close()
	select {
	case <-s.served:
	case <-time.After(5 * time.Second):
		s.t.Fatal("the server did not end when its input closed")
	}
}

func countingSetup(t *testing.T) (self, calls, state string, store *session.Store) {
	t.Helper()
	dir := t.TempDir()
	self = filepath.Join(dir, "frostline")
	if err := os.WriteFile(self, []byte(countingFront), 0o700); err != nil { //nolint:gosec // a test executable
		t.Fatal(err)
	}
	calls = filepath.Join(dir, "calls.log")
	t.Setenv("CALLS", calls)
	t.Setenv(session.Env, "")
	t.Setenv(session.PipeEnv, "")
	t.Setenv("XDG_STATE_HOME", t.TempDir()) // the run's own locks
	state = t.TempDir()
	store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	return self, calls, state, store
}

const executeLine = `{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 1"}}}`

// A second connection of a named session that leaves unused ends the record; the first, still serving, writes it again at its
// next execute and runs it with its keeper.
func TestAConnectionWhoseSessionAnotherConnectionEndedWritesItAgain(t *testing.T) {
	self, calls, state, store := countingSetup(t)
	first := startIdleServer(t, state, self, "shared1")
	first.answer("1")
	second := startIdleServer(t, state, self, "shared1")
	second.answer("1")
	second.stop()
	if store.Has("shared1") {
		t.Fatal("the second connection's leaving left the record")
	}
	first.send(executeLine)
	if out := first.answer("5"); !strings.Contains(out, `\"cmd\":\"run\"`) {
		t.Fatalf("execute %s", out)
	}
	waitForCalls(t, calls, session.KeeperCommand+" shared1")
	if record := store.Read("shared1"); record == nil || record.Unused {
		t.Fatalf("record %+v", record)
	}
	first.stop()
	waitForCalls(t, calls, session.KeeperCommand+" shared1", session.KeeperCommand+" shared1")
}

// An execute whose session cannot be marked used is refused, and the connection's leaving does not end the record.
func TestAnExecuteWhoseSessionCannotBeMarkedUsedIsRefused(t *testing.T) {
	self, calls, state, store := countingSetup(t)
	server := startIdleServer(t, state, self, "ro2")
	server.answer("1")
	blocker := filepath.Join(store.Root(), ".ro2."+strconv.Itoa(os.Getpid())+".tmp")
	if err := os.Mkdir(blocker, 0o700); err != nil {
		t.Fatal(err)
	}
	server.send(executeLine)
	if out := server.answer("5"); !strings.Contains(out, `"isError":true`) || !strings.Contains(out, "could not be marked used") {
		t.Fatalf("execute %s", out)
	}
	server.stop()
	if got := readCallLog(t, calls); len(got) != 0 {
		t.Fatalf("a refused execute ran %q", got)
	}
	if !store.Has("ro2") {
		t.Fatal("a connection that asked for a run ended its record without a teardown")
	}
}

// A search lists the devices through the front (a read) and leaves the session unused: no keeper, and no record after it leaves.
func TestASearchLeavesTheSessionUnused(t *testing.T) {
	self, calls, state, store := countingSetup(t)
	server := startIdleServer(t, state, self, "search1")
	server.answer("1")
	server.send(`{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"search","arguments":{"query":"tap"}}}`)
	server.answer("6")
	if record := store.Read("search1"); record == nil || !record.Unused {
		t.Fatalf("after a search: %+v", record)
	}
	server.stop()
	for _, call := range readCallLog(t, calls) {
		if strings.HasPrefix(call, session.KeeperCommand) {
			t.Fatalf("a search started a keeper: %q", readCallLog(t, calls))
		}
	}
	if store.Has("search1") {
		t.Fatal("a session that only searched outlived its connection")
	}
}

// A session the core marked used (a device of it started outside this connection's execute: session.Store.MarkUsed) gets its
// keeper as its connection leaves, which ends it after its grace.
func TestASessionTheCoreMarkedUsedGetsItsKeeperAtTheEnd(t *testing.T) {
	self, calls, state, store := countingSetup(t)
	server := startIdleServer(t, state, self, "core1")
	server.answer("1")
	if err := store.MarkUsed("a-core1", ""); err != nil {
		t.Fatal(err)
	}
	server.stop()
	waitForCalls(t, calls, session.KeeperCommand+" core1")
	if record := store.Read("core1"); record == nil || record.Unused || record.LeftPID != os.Getpid() {
		t.Fatalf("record %+v", record)
	}
}
