package main

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/remote"
	"frostline/schema"
)

// oneFrame is a recording's archive with one file.
func oneFrame(t *testing.T) []byte {
	t.Helper()
	var archive bytes.Buffer
	w := tar.NewWriter(&archive)
	err := errors.Join(w.WriteHeader(&tar.Header{Name: "frames/0.png", Mode: 0o600, Size: 5}), func() error { _, err := io.WriteString(w, "frame"); return err }(), w.Close())
	if err != nil {
		t.Fatal(err)
	}
	return archive.Bytes()
}

// sendRecording is a core's answer to a recording: its events, the archive, and a good exit.
func sendRecording(conn *wire.Conn, events []wire.Event, archive []byte) error {
	for _, event := range events {
		if err := conn.Send(event); err != nil {
			return err
		}
	}
	reader, writer, err := os.Pipe()
	if err != nil {
		return err
	}
	sendErr := conn.Send(wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: int64(len(archive))}, reader)
	_, writeErr := writer.Write(archive)
	return errors.Join(sendErr, writeErr, writer.Close(), reader.Close(), conn.Send(wire.Exit{Code: 0}))
}

var namedTake = wire.Event{Kind: wire.EventTake, Data: json.RawMessage(`{"instance":"one"}`)} //nolint:gochecknoglobals // a test's constant

// recordArgsBefore are the arguments of record that a core from before the receipt knows. It refuses a call with any other name in it.
var recordArgsBefore = []string{"out", "seconds", "background", "stop", "owner", "status", "start_on_motion", "min_frames", "quiet", "element", //nolint:gochecknoglobals // a fixed list
	"rect", "region", "scale", "video", "native", "max_mb", "fps", "slowmo", "strip", "strip_every", "strip_count", "layers", "deadline"}

// recordAt runs `frostline record DIR` against a local core that serves calls and gives back what they were. word answers all but the
// first.
func recordAt(t *testing.T, dir string, events []wire.Event, dropped bool, word wire.Exit) (code int, said string, calls []wire.Call) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), testHang)
	defer cancel()
	socket, err := os.MkdirTemp("/tmp", "flr") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(socket) }()
	path := filepath.Join(socket, "core.sock")
	listener, err := listenTestSocket(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	archive, done := oneFrame(t), make(chan struct{})
	go func() {
		defer close(done)
		for serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
			calls = append(calls, *call)
			if len(calls) > 1 {
				return conn.Send(word)
			}
			if dropped {
				return conn.Send(events[0])
			}
			_ = sendRecording(conn, events, archive) // a front that gave up is the test's point
			return nil
		}) == nil {
		}
	}()
	var stdout, stderr bytes.Buffer
	app := frontend{legacy: func(string, []string) int { return 125 }, stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" },
		lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: path}}
	code = callParsed(ctx, t, &app, []string{"record", dir, "--seconds", "1"}, false)
	_ = listener.Close()
	<-done
	return code, stdout.String() + stderr.String(), calls
}

// The box is told that a recording arrived once its files are written, by the name it gave, and only then; a person whose recording did
// not arrive reads the command that returns it.
func TestTheBoxIsToldOnlyOfARecordingThatIsWritten(t *testing.T) {
	folder := func() string {
		parent, err := filepath.EvalSymlinks(t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		return filepath.Join(parent, "my take")
	}
	dir := folder()
	other := wire.Event{Kind: "record.other", Data: json.RawMessage(`{"instance":"two"}`)}
	code, said, calls := recordAt(t, dir, []wire.Event{namedTake, other}, false, wire.Exit{})
	if want := `{"out":"` + dir + `","received":"one"}`; code != 0 || len(calls) != 2 || calls[1].Verb != "record" || string(calls[1].Args) != want || calls[1].ID == calls[0].ID {
		t.Fatalf("written: exit %d %s, calls %+v", code, said, calls)
	}
	if _, err := os.Stat(filepath.Join(dir, "frames", "0.png")); err != nil {
		t.Fatal(err)
	}
	var args map[string]json.RawMessage
	if err := json.Unmarshal(calls[0].Args, &args); err != nil || len(args) < 2 {
		t.Fatalf("%s: %v", calls[0].Args, err)
	}
	for name := range args {
		if !slices.Contains(recordArgsBefore, name) {
			t.Errorf("a core from before the receipt refuses every recording: it is sent %q", name)
		}
	}
	if code, said, calls = recordAt(t, folder(), nil, false, wire.Exit{}); code != 0 || len(calls) != 1 {
		t.Fatalf("a core that names no recording: exit %d %s, calls %+v", code, said, calls)
	}

	// Written, and the box did not let go of its copy: one line says so and how to free it, and the call is still good.
	for _, refused := range []wire.Code{wire.CodeDeviceFailure, wire.CodeUsage} {
		want := refused != wire.CodeUsage // usage: no such recording any more
		dir = folder()
		code, said, calls = recordAt(t, dir, []wire.Event{namedTake}, false, wire.Exit{Code: 1, Error: &wire.Error{Code: refused, Message: "no"}})
		line := "frostline: the recording is written, and the box keeps a copy until the device starts again: it could not be told. To free that room now: frostline record --stop '" + dir + "'\n"
		if code != 0 || len(calls) != 2 || strings.Contains(said, line) != want || strings.Contains(said, "keeps a copy") != want {
			t.Errorf("%s: exit %d %s, calls %+v", refused, code, said, calls)
		}
	}

	blocked := folder()
	if err := os.MkdirAll(blocked, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(blocked, "frames"), nil, 0o600); err != nil { // a file where the recording has a folder
		t.Fatal(err)
	}
	for name, tc := range map[string]struct {
		dir     string
		dropped bool
		code    int
	}{"not written": {blocked, false, 125}, "the core went away": {folder(), true, 1}} {
		code, said, calls = recordAt(t, tc.dir, []wire.Event{namedTake}, tc.dropped, wire.Exit{})
		if code != tc.code || len(calls) != 1 || !strings.Contains(said, "  Next:  frostline record --stop '"+tc.dir+"'\n  Hint:  it returns what the box has of the recording") {
			t.Errorf("%s: exit %d %s, calls %+v", name, code, said, calls)
		}
	}
}

// testRecordFront names the core that the test binary, run as a front, records at.
const testRecordFront = "FROSTLINE_TEST_RECORD_FRONT"

func testRecord(core, dir, umask string) int {
	if mask, err := strconv.ParseInt(umask, 8, 32); err == nil {
		syscall.Umask(int(mask))
	}
	catalog, err := schema.Commands()
	if err != nil {
		return 125
	}
	parsed, err := argparse.Parse(&catalog, []string{"record", dir, "--seconds", "1"}, argparse.Options{})
	if err != nil {
		return 125
	}
	app := frontend{stdout: os.Stdout, stderr: os.Stderr, getenv: func(string) string { return "" },
		lookupEnv: func(string) (string, bool) { return "", false }, client: local.Client{Socket: core}}
	return app.callCore(context.Background(), &catalog, parsed, callTarget{}, wire.TTY{}, wire.OriginCLI, false)
}

// frontAt starts the test binary as a front that records into dir at a core of the test's.
func frontAt(t *testing.T, dir, umask string) (*exec.Cmd, net.Listener, *bytes.Buffer) {
	t.Helper()
	socket, err := os.MkdirTemp("/tmp", "flr") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(socket) })
	path := filepath.Join(socket, "core.sock")
	listener, err := listenTestSocket(t.Context(), path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	var said bytes.Buffer
	front := exec.CommandContext(t.Context(), os.Args[0], dir, umask) //nolint:gosec // this test binary
	front.Env = append(os.Environ(), testRecordFront+"="+path)
	front.Stdout, front.Stderr = &said, &said
	if err = front.Start(); err != nil {
		t.Fatal(err)
	}
	return front, listener, &said
}

// A recording that is written and not on the disk is not confirmed: here its frame cannot be opened again, by the front's own umask.
func TestARecordingThatIsNotOnTheDiskIsNotConfirmed(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("root opens every file")
	}
	dir := t.TempDir()
	if err := os.Mkdir(filepath.Join(dir, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	front, listener, said := frontAt(t, dir, "0400")
	archive := oneFrame(t)
	if err := serveTestCall(listener, func(conn *wire.Conn, _ *wire.Call) error {
		_ = sendRecording(conn, []wire.Event{namedTake}, archive)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	err := front.Wait() // with a word it would wait for an answer that nobody gives
	if front.ProcessState.ExitCode() != 125 || !strings.Contains(said.String(), "frames/0.png to the disk") || !strings.Contains(said.String(), "frostline record --stop "+dir) {
		t.Fatalf("%v: %s", err, said)
	}
	if _, err = os.Lstat(filepath.Join(dir, "frames", "0.png")); err != nil {
		t.Fatal(err)
	}
}

// A Ctrl-C ends a front whose box does not answer the word: the recording is written, and nothing else reads interrupts by then.
func TestAnInterruptEndsTheWaitForTheBox(t *testing.T) {
	if signal.Ignored(os.Interrupt) {
		t.Skip("this test run ignores interrupts (a background job of a script), and so do its children")
	}
	dir := filepath.Join(t.TempDir(), "take")
	front, listener, _ := frontAt(t, dir, "")
	ended := make(chan error, 1)
	archive := oneFrame(t)
	for _, reply := range []func(*wire.Conn, *wire.Call) error{
		func(conn *wire.Conn, _ *wire.Call) error {
			return sendRecording(conn, []wire.Event{namedTake}, archive)
		},
		func(*wire.Conn, *wire.Call) error { // the word: no answer, and then the interrupt
			go func() { ended <- front.Wait() }()
			if signalErr := front.Process.Signal(os.Interrupt); signalErr != nil {
				return signalErr
			}
			select {
			case <-ended:
				return nil
			case <-time.After(receiptWait / 2):
				_ = front.Process.Kill()
				return errors.New("the front still waits")
			}
		},
	} {
		if err := serveTestCall(listener, reply); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := os.Stat(filepath.Join(dir, "frames", "0.png")); err != nil {
		t.Fatal(err)
	}
}

// takeRemote is a box that records: it names the recording and then hands it over, or fails as set.
type takeRemote struct {
	fail    error
	archive []byte
	calls   []wire.Call
}

func (f *takeRemote) Call(ctx context.Context, call *wire.Call, _ *callerio.Transfer, streams local.Streams, _ <-chan os.Signal, sink local.ArtifactSink) (wire.Exit, error) {
	f.calls = append(f.calls, *call)
	if len(f.calls) > 1 {
		return wire.Exit{}, nil
	}
	if err := streams.Event(namedTake); err != nil || f.fail != nil {
		return wire.Exit{}, errors.Join(err, f.fail)
	}
	file, err := os.CreateTemp("", "parked")
	if err != nil {
		return wire.Exit{}, err
	}
	defer func() { _ = file.Close(); _ = os.Remove(file.Name()) }()
	if _, err = file.Write(f.archive); err != nil {
		return wire.Exit{}, err
	}
	return wire.Exit{}, sink(ctx, wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: int64(len(f.archive))}, file)
}

// Through a context the word goes to the same box and device, and the command names both.
func TestARemoteRecordingIsConfirmedToItsBox(t *testing.T) {
	for name, tc := range map[string]struct {
		fail       error
		said, also string
		code       int
		calls      int
	}{
		"it arrived":               {nil, "", "", 0, 2},
		"its output was not there": {&https.OutputError{Err: errors.New("gone")}, "--stop", "could not be fetched", 125, 1},
		"the link dropped":         {&url.Error{Op: "Post", URL: "https://box.example:7401/v2/call", Err: io.ErrUnexpectedEOF}, "--stop", "the connection to the box", 1, 1},
		"interrupted twice":        {local.ErrInterrupted, "--stop", "", 130, 1},
	} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t, "")
			r.save(t, "one", "")
			box := &takeRemote{archive: oneFrame(t), fail: tc.fail}
			r.app.dial = func(remote.Resolved) (remoteCaller, error) { return box, nil }
			parent, err := filepath.EvalSymlinks(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			dir := filepath.Join(parent, "take")
			code := r.run(t, "--device", "d1", "record", dir, "--seconds", "1")
			said := r.stdout.String() + r.stderr.String()
			want := tc.said
			if want != "" {
				want = "  Next:  frostline --context one --device d1 record --stop " + dir + "\n"
			}
			if code != tc.code || len(box.calls) != tc.calls || !strings.Contains(said, want) || !strings.Contains(said, tc.also) {
				t.Fatalf("exit %d %s, calls %+v", code, said, box.calls)
			}
			if tc.calls == 2 && (string(box.calls[1].Args) != `{"out":"`+dir+`","received":"one"}` || box.calls[1].Device != "d1") {
				t.Fatalf("told %+v", box.calls[1])
			}
		})
	}
}
