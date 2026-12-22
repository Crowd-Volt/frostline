package main

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/remote"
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

var namedTake = wire.Event{Kind: wire.EventTake, Data: json.RawMessage(`{"instance":"one"}`)} //nolint:gochecknoglobals // a test's constant

// recordAt runs `frostline record DIR` against a local core that serves up to two calls and gives back what they were.
func recordAt(t *testing.T, dir string, events []wire.Event, dropped bool) (code int, said string, calls []wire.Call) {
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
				return conn.Send(wire.Exit{Code: 0})
			}
			for _, event := range events {
				if sendErr := conn.Send(event); sendErr != nil {
					return sendErr
				}
			}
			if dropped {
				return nil
			}
			reader, writer, pipeErr := os.Pipe()
			if pipeErr != nil {
				return pipeErr
			}
			sendErr := conn.Send(wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: int64(len(archive))}, reader)
			_, writeErr := writer.Write(archive)
			_ = errors.Join(sendErr, writeErr, writer.Close(), reader.Close(), conn.Send(wire.Exit{Code: 0})) // a front that gave up is the test's point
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
	code, said, calls := recordAt(t, dir, []wire.Event{namedTake, other}, false)
	if want := `{"out":"` + dir + `","received":"one"}`; code != 0 || len(calls) != 2 || calls[1].Verb != "record" || string(calls[1].Args) != want || calls[1].ID == calls[0].ID {
		t.Fatalf("written: exit %d %s, calls %+v", code, said, calls)
	}
	if _, err := os.Stat(filepath.Join(dir, "frames", "0.png")); err != nil {
		t.Fatal(err)
	}
	if code, said, calls = recordAt(t, folder(), nil, false); code != 0 || len(calls) != 1 {
		t.Fatalf("a core that names no recording: exit %d %s, calls %+v", code, said, calls)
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
		code, said, calls = recordAt(t, tc.dir, []wire.Event{namedTake}, tc.dropped)
		if code != tc.code || len(calls) != 1 || !strings.Contains(said, "frostline record --stop '"+tc.dir+"'   (returns what the box has of the recording") {
			t.Errorf("%s: exit %d %s, calls %+v", name, code, said, calls)
		}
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
				want = "frostline --context one record --stop " + dir + " --device d1   ("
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
