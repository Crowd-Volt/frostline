package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// A file the stage's own folders could not give back is answered by what failed: the stage's folders are the core's private ones,
// so their paths are only in the core's log, and the next step says where that is.
func TestHandBackFailuresNameNoPrivateFolder(t *testing.T) {
	t.Parallel()
	private := func(t *testing.T, s *testStage, said string) {
		t.Helper()
		for _, dir := range []string{s.root, s.device, s.tree} {
			if strings.Contains(said, dir) {
				t.Fatalf("the answer names the private folder %s: %s", dir, said)
			}
		}
	}
	t.Run("device spawn", func(t *testing.T) {
		t.Parallel()
		s := newTestStage(t)
		s.handle.Work = &fake.Workspace{Dir: s.root, Device: s.device, Tree: s.tree, AddFails: errors.New("read " + s.device + "/test-1/same-path/0/out.nib: input/output error")}
		s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			spawnSaid(t, in, "", "")
			return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
		}
		c, out, errOut := spawnCall(t, s, `{"program":"/usr/bin/t","same_path":["/home/a/out"],"same_path_rw":true,"evidence_dir":"/home/a/back"}`, 1, newArtifacts())
		if _, err := (Spawn{s.handle}).Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		private(t, s, out.String()+errOut.String())
		if obj := answerOf(t, out); obj["message"] != "what the tool wrote could not be handed back: a written file could not be read" ||
			str(obj, "next") != "frostline --device u1002-d1 report --out /tmp" || !strings.HasSuffix(str(obj, "hint"), service.InCoreLog) {
			t.Fatalf("answer %v", obj)
		}
	})
	t.Run("headless test", func(t *testing.T) {
		t.Parallel()
		s := newTestStage(t)
		s.runner.headless = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) { // it ran, but left no headless.stdout
			return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
		}
		c, out, errOut := s.request(t, `{"headless":true,"target":"/p/Demo.xctest"}`, newArtifacts())
		if _, err := s.handle.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		private(t, s, out.String()+errOut.String())
		if obj := answerOf(t, out); obj["message"] != "the headless run's output could not be handed back: the run's headless.stdout could not be read" ||
			str(obj, "next") != "frostline --device u1002-d1 report --out /tmp" || !strings.HasSuffix(str(obj, "hint"), service.InCoreLog) {
			t.Fatalf("answer %v", obj)
		}
	})
	t.Run("test's written files", func(t *testing.T) {
		t.Parallel()
		s := newTestStage(t)
		s.handle.Work = &fake.Workspace{Dir: s.root, Device: s.device, Tree: s.tree, AddFails: errors.New("read " + s.device + "/test-1/same-path/0/a.txt: input/output error")}
		s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			summaryOf(t, in, passing())
			return ports.StopAnswer{}, nil
		}
		c, out, errOut := s.request(t, `{"target":"/p/Demo.xctestrun","same_path":["/a"],"same_path_rw":true,"evidence_dir":"/ev"}`, newArtifacts())
		c.Inputs = sameInputs(t, 1)
		if _, err := s.handle.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		private(t, s, out.String()+errOut.String())
		if skipped := anyStrings(answerOf(t, out)["same_path_skipped"]); len(skipped) != 1 ||
			skipped[0] != "what the test wrote could not be handed back: a written file could not be read" {
			t.Fatalf("skipped %q", skipped)
		}
	})
}

// brokenRecords is the record verb's session store failing with a message that names the account's state folder.
type brokenRecords struct {
	*downHarness
	err error
}

func (b brokenRecords) Get(context.Context, string) ([]byte, bool, error) { return nil, false, b.err }

// A take whose device record cannot be read is answered by what failed; the store's own words, which name its files, are the core's
// log's.
func TestARecordWhoseSessionRecordCannotBeReadNamesNoFolder(t *testing.T) {
	const state = "/home/alice/.local/state/frostline/control-socket/tap-state.sqlite"
	h := newRecord(t, nil)
	h.record.Sessions = brokenRecords{h.downHarness, errors.New("open " + state + ": database is locked")}
	var out strings.Builder
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "alice", UID: 1001}}, Stdout: &out, Stderr: &out,
		Output: wire.OutputJSON, Args: recordArgs(t, `{"out":"`+callerPath+`"}`), Device: "d1"}
	_, err := h.record.Handle(t.Context(), c)
	var f *service.Failure
	if !errors.As(err, &f) || f.Message != "the device's session record could not be read" || f.Said().Hint != service.InCoreLog ||
		strings.Contains(f.Message+out.String(), state) {
		t.Fatalf("got %v (%+v), %q", err, f.Said(), out.String())
	}
}
