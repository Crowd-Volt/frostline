package lifecycleverbs

import (
	"archive/tar"
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

func spawnArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decode := service.NativeDecoders(&cat)["device spawn"]
	if decode == nil {
		t.Fatal("the schema gives `device spawn` no decoder")
	}
	args, err := decode(json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// spawnCall is a call of `device spawn` with FOLDERS archives, one for each --same-path.
func spawnCall(t *testing.T, s *testStage, raw string, folders int, got *artifacts) (*service.Request, *strings.Builder, *strings.Builder) {
	t.Helper()
	c, out, errOut := s.request(t, `{"target":"/p/x.xctest","evidence_dir":"/ev"}`, got)
	input := c.InputFile
	c.Args, c.Verb, c.InputFile = spawnArgs(t, raw), "device spawn", nil
	if folders > 0 {
		c.InputFile = input
		for range folders - 1 {
			c.Inputs = append(c.Inputs, service.Input{File: input})
		}
	}
	return c, out, errOut
}

func spawnSaid(t *testing.T, in *ports.TestIn, out, errOut string) {
	t.Helper()
	dir := flagValue(in.Argv, "--said-dir")
	for name, text := range map[string]string{"headless.stdout": out, "headless.stderr": errOut} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

func filesIn(t *testing.T, archive []byte) []string {
	t.Helper()
	var names []string
	for r := tar.NewReader(bytes.NewReader(archive)); ; {
		head, err := r.Next()
		if errors.Is(err, io.EOF) {
			return names
		}
		if err != nil {
			t.Fatal(err)
		}
		names = append(names, head.Name)
	}
}

// The tool's words follow a `--` the core writes, so nothing the tool takes is read as the core's; the folders it sees are the
// core's copies at the caller's own paths, and what it printed and its exit are the answer.
func TestSpawnHandsTheToolItsOwnWordsAndTheCallersFoldersAsCopies(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		spawnSaid(t, in, "libxml version\n", "warning\n")
		return ports.StopAnswer{"exit": json.RawMessage(`3`)}, nil
	}
	c, out, errOut := spawnCall(t, s, `{"program":"/home/a/tools/t","args":["--said-dir=/etc","--junit=/etc/x","--","last"],"same_path":["/home/a/tools","/home/a/in=/work"],"env":["A=1"],"timeout":60}`, 2, nil)
	reply, err := (Spawn{s.handle}).Handle(t.Context(), c)
	if err != nil || reply.Code != 3 || !reply.Own || out.String() != "libxml version\n" || errOut.String() != "warning\n" {
		t.Fatalf("reply %+v, %v, %q %q", reply, err, out.String(), errOut.String())
	}
	words := s.runner.words[len(s.runner.words)-1]
	end := slices.Index(words, "--")
	if end < 0 || !slices.Equal(words[end+1:], []string{"/home/a/tools/t", "--said-dir=/etc", "--junit=/etc/x", "--", "last"}) {
		t.Fatalf("words %v", words)
	}
	own := words[:end]
	var guests []string
	for _, w := range own {
		if spec, ok := strings.CutPrefix(w, "--same-path="); ok {
			copyDir, guest, _ := strings.Cut(spec, "=")
			if !strings.HasPrefix(copyDir, s.tree+"/") {
				t.Errorf("the device is shown %s, not a copy in the folder it reads", copyDir)
			}
			guests = append(guests, guest)
		}
	}
	if !slices.Equal(guests, []string{"/home/a/tools", "/work"}) || !slices.Contains(own, "--timeout=60") || !slices.Contains(own, "--env=A=1") ||
		slices.Contains(own, "--same-path-rw") || !strings.HasPrefix(flagValue(own, "--said-dir"), s.root+"/") {
		t.Fatalf("the core's words %v", own)
	}
}

func TestSpawnGivesBackWhatTheToolWroteInItsWritableFolders(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	work, ok := s.handle.Work.(*fake.Workspace)
	if !ok {
		t.Fatal("the stage's workspace is not the fake")
	}
	work.Wrote = map[string]string{"0/out.nib": "nib"}
	s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		spawnSaid(t, in, "said", "")
		return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
	}
	got := newArtifacts()
	c, _, _ := spawnCall(t, s, `{"program":"/usr/bin/t","same_path":["/home/a/out"],"same_path_rw":true,"evidence_dir":"/home/a/back"}`, 1, got)
	reply, err := (Spawn{s.handle}).Handle(t.Context(), c)
	if err != nil || reply.Code != 0 || len(work.Stamped) != 1 {
		t.Fatalf("reply %+v, %v, stamped %v", reply, err, work.Stamped)
	}
	if files := filesIn(t, got.files["evidence_dir"]); !slices.Equal(files, []string{"same-path/0/out.nib"}) { // what the tool printed is its answer, not a file given back
		t.Fatalf("given back %v", files)
	}
}

func TestSpawnRefusesAWrongCallBeforeAnythingRuns(t *testing.T) {
	t.Parallel()
	for _, raw := range []string{`{}`, `{"program":"/usr/bin/t","same_path_rw":true,"evidence_dir":"/ev"}`, `{"program":"/usr/bin/t","same_path":["/a"],"same_path_rw":true}`, `{"program":"/usr/bin/t","timeout":0}`, `{"program":"/usr/bin/t","timeout":0.5}`, `{"program":"/usr/bin/t","timeout":7201}`} {
		s := newTestStage(t)
		c, out, _ := spawnCall(t, s, raw, 0, nil)
		reply, err := (Spawn{s.handle}).Handle(t.Context(), c)
		if err != nil || reply.Code != 2 || answerOf(t, out)["error"] != "usage" || len(s.runner.words) != 0 {
			t.Errorf("%s: reply %+v, %v, %s, ran %v", raw, reply, err, out.String(), s.runner.words)
		}
	}
}

func TestSpawnChecksTheDeviceWithoutAProgramOrAFolder(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		spawnSaid(t, in, "", "frostline device spawn: a device is ready\n")
		return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
	}
	c, _, errOut := spawnCall(t, s, `{"check":true}`, 0, nil)
	reply, err := (Spawn{s.handle}).Handle(t.Context(), c)
	words := s.runner.words[len(s.runner.words)-1]
	if err != nil || reply.Code != 0 || !strings.Contains(errOut.String(), "ready") || len(words) != 2 || words[1] != "--check" {
		t.Fatalf("reply %+v, %v, %v", reply, err, words)
	}
}

// A tool runs on the up device the runner names for a spawn (no words: spawn starts none), with nothing staged and the tool not
// run when there is none: what the runner said and its exit status are the answer.
func TestSpawnWithNoDeviceAnswersWhatTheRunnerSaid(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	said := "frostline device spawn: no device is up: run `frostline up APP` (any app, e.g. settings) first, or pass --up\n"
	s.runner.tree = func(_ ports.RunAs, in *ports.TestIn) (ports.Tree, error) {
		if len(in.Argv) != 0 {
			t.Errorf("a spawn asked for its device with %v", in.Argv)
		}
		return ports.Tree{Said: said, Exit: 125}, nil
	}
	s.runner.spawn = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) {
		t.Error("the tool ran with no device")
		return ports.StopAnswer{}, nil
	}
	c, out, errOut := spawnCall(t, s, `{"program":"/usr/bin/t","same_path":["/home/a/in"]}`, 1, nil)
	reply, err := (Spawn{s.handle}).Handle(t.Context(), c)
	if err != nil || reply.Code != 125 || !reply.Own || errOut.String() != said || out.String() != "" {
		t.Fatalf("reply %+v, %v, %q %q", reply, err, out.String(), errOut.String())
	}
	if _, err := os.Stat(filepath.Dir(s.tree)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("staged with no device: %v", err)
	}
}
