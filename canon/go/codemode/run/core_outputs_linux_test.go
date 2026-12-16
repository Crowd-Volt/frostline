//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/artifacts"
	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
)

// test_output_sessions (REVIEW-2008 J1): every agent session has its own out/. Two sessions' brokers share one caller area, yet
// neither reads, overwrites nor publishes the other's outputs, a call publishes only what it wrote, and a failure names no host
// path. The brokers are in one process, as `frostline mcp` runs them, and that process's environment names another session
// : each broker's session is its own run's, handed to it.

// arIntruder is the session the process environment names: no broker of these tests acts for it.
const arIntruder = "intruder"

// arCaptures is a fake client of SESSION's run: frame step writes the capture it is given (its content names the session that
// wrote it), a multitouch plan or a flow beside it reads it back and writes nothing; a missing capture fails with the host path,
// as the core's lstat error does.
func arCaptures(session string) func(argv []string) jsonValue {
	return func(argv []string) jsonValue { return arCapture(session, argv) }
}

func arCapture(session string, argv []string) jsonValue {
	if argv[3] == "frame" {
		var out string
		for _, word := range argv[4:] {
			if strings.HasPrefix(word, "--out=") {
				out = strings.TrimPrefix(word, "--out=")
				break
			}
		}
		if err := os.MkdirAll(out, 0o700); err != nil {
			return runjson.Object{"ok": false, "error": "io", "message": err.Error()}
		}
		if err := os.WriteFile(filepath.Join(out, "tree-stop.json"), []byte(session), 0o600); err != nil {
			return runjson.Object{"ok": false, "error": "io", "message": err.Error()}
		}
		return runjson.Object{"ok": true, "cmd": "frame", "out": out}
	}
	var path string
	for _, word := range argv[5:] {
		if !strings.HasPrefix(word, "-") {
			path = word
			break
		}
	}
	if filepath.Ext(path) == ".yaml" {
		path = filepath.Dir(path) // a flow file in the capture's folder
	}
	written, err := os.ReadFile(filepath.Join(path, "tree-stop.json")) // #nosec G304 -- a test area
	if err != nil {
		return runjson.Object{"ok": false, "cmd": "motion", "error": "not-found",
			"message": "lstat " + path + "/tree-stop.json: no such file or directory"}
	}
	return runjson.Object{"ok": true, "cmd": "motion", "frames": 11, "writer": string(written)}
}

// arOutputs is one caller area (a state folder) that every session's broker shares.
type arOutputs struct {
	t     *testing.T
	state string
	root  string
}

func arNewOutputs(t *testing.T) *arOutputs {
	t.Helper()
	state, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	root := filepath.Join(state, "code-mode-files")
	if err := os.MkdirAll(root, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("FROSTLINE_SESSION", arIntruder)
	return &arOutputs{t: t, state: state, root: root}
}

func (o *arOutputs) call(session, path string, options runjson.Object) runjson.Object {
	o.t.Helper()
	b, err := NewBroker(&BrokerOptions{Caller: &fakeCaller{reply: arCaptures(session)}, RunID: "r-" + session, Device: "a-" + session,
		State: o.state, Session: session})
	if err != nil {
		o.t.Fatal(err)
	}
	return b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{"path": path, "options": options}})
}

func (o *arOutputs) workspace(session string) string {
	o.t.Helper()
	mine, err := runverbs.Workspace(runverbs.Area{Root: o.root, Session: session})
	if err != nil {
		o.t.Fatal(err)
	}
	return mine
}

// arRead is a test file's text, empty when it cannot be read.
func arRead(path string) string {
	data, _ := os.ReadFile(path) // #nosec G304 -- a file of the test's own area
	return string(data)
}

func arStep(output string) runjson.Object {
	return runjson.Object{"count": 1, "output": output}
}

func arPlan(plan string) runjson.Object {
	return runjson.Object{"kind": "multitouch", "planFile": plan}
}

func TestASessionNeverReadsOrOverwritesAnotherSessionsOutput(t *testing.T) {
	o := arNewOutputs(t)
	if got := o.call("sessb", "frame.step", arStep("out/tap-motion")); got["ok"] != true {
		t.Fatalf("sessb's step: %v", got)
	}
	if got := o.call("sessa", "gesture", arPlan("out/tap-motion")); got["error"] != "not-found" {
		t.Fatalf("sessa read sessb's capture: %v", got) // B's capture is not at A's out/tap-motion
	}
	if got := o.call("sessa", "frame.step", arStep("out/tap-motion")); got["ok"] != true {
		t.Fatalf("sessa's step: %v", got)
	}
	if got := o.call("sessb", "gesture", arPlan("out/tap-motion")); got["ok"] != true {
		t.Fatalf("sessb's plan: %v", got)
	}
	for _, session := range []string{"sessa", "sessb"} { // each wrote its own capture; A's stop left B's as it was
		mine := o.workspace(session)
		if want := filepath.Join(o.root, "out", artifacts.Workspace, session); mine != want {
			t.Fatalf("workspace %s, want %s", mine, want)
		}
		if got := arRead(filepath.Join(mine, "tap-motion", "tree-stop.json")); got != session {
			t.Fatalf("%s's capture was written by %q", session, got)
		}
	}
	if got := filepath.Base(o.workspace("")); got != "_none" { // not a valid session id, so no session's
		t.Fatalf("the workspace of no session is %s", got)
	}
	if _, err := os.Lstat(filepath.Join(o.root, "out", artifacts.Workspace, arIntruder)); err == nil {
		t.Fatal("a run wrote to the folder of the session the process environment names")
	}
}

// REVIEW-2008b L6: a folder at out/.code/NAME that this code did not make for session NAME (a flat output from before 0.1, or
// one a person put there later) is not that session's out/.
func TestOutputsFromBeforeSessionsAreNoSessions(t *testing.T) {
	o := arNewOutputs(t)
	area := filepath.Join(o.root, "out", artifacts.Workspace)
	for i, plantedAfter := range []bool{false, true} {
		if plantedAfter {
			if got := o.call("sessb", "frame.step", arStep("out/x")); got["ok"] != true {
				t.Fatalf("sessb's step: %v", got)
			}
		}
		name := "legacy" + string(rune('0'+i))
		if err := os.MkdirAll(filepath.Join(area, name, "cap8b"), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(area, name, "cap8b", "tree-stop.json"), []byte("sessb"), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := o.call(name, "gesture", arPlan("out/cap8b")); got["error"] != "not-found" {
			t.Fatalf("%s read a folder it did not make: %v", name, got)
		}
		moved, _ := filepath.Glob(filepath.Join(area, "_legacy", name+".*"))
		if len(moved) != 1 {
			t.Fatalf("moved %v", moved)
		}
		if got := arRead(filepath.Join(moved[0], "cap8b", "tree-stop.json")); got != "sessb" {
			t.Fatalf("a person does not find the old folder: %q", got)
		}
		if got := o.call(name, "frame.step", arStep("out/cap8b")); got["ok"] != true {
			t.Fatalf("%s's step: %v", name, got)
		}
		if got := arRead(filepath.Join(area, name, "cap8b", "tree-stop.json")); got != name {
			t.Fatalf("%s's capture was written by %q", name, got)
		}
		if moved, _ = filepath.Glob(filepath.Join(area, "_legacy", name+".*")); len(moved) != 1 { // the session's own area stays
			t.Fatalf("moved again: %v", moved)
		}
	}
}

func TestACallPublishesOnlyWhatItWrote(t *testing.T) {
	o := arNewOutputs(t)
	saved := o.call("sessa", "frame.step", arStep("out/acap"))
	if handles, _ := saved["artifacts"].([]any); len(handles) != 1 {
		t.Fatalf("the step published %v", saved)
	}
	flow := filepath.Join(o.workspace("sessa"), "acap", "flow.yaml")
	if err := os.WriteFile(flow, []byte("appId: x\n---\n- launchApp\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	flowed := o.call("sessa", "test.flow", runjson.Object{"file": "out/acap/flow.yaml", "output": "out/acap"})
	if flowed["ok"] != true {
		t.Fatalf("the flow: %v", flowed)
	}
	if _, has := flowed["artifacts"]; has { // the flow wrote nothing: the folder it named is not published again
		t.Fatalf("the flow published %v", flowed["artifacts"])
	}
	listed, err := artifacts.List(o.root, runjson.Object{}, "sessa")
	if err != nil {
		t.Fatal(err)
	}
	if rows, _ := listed["artifacts"].([]any); len(rows) != 1 {
		t.Fatalf("listed %v", listed)
	}
}

func TestAFailureNamesTheCallersFilesNotTheHostPath(t *testing.T) {
	o := arNewOutputs(t)
	reply := o.call("sessa", "gesture", arPlan("out/tap-motion/nothing"))
	if reply["error"] != "not-found" {
		t.Fatalf("reply %v", reply)
	}
	if strings.Contains(string(runjson.Encode(reply)), o.root) {
		t.Fatalf("the reply names the host path: %v", reply)
	}
	if message, _ := reply["message"].(string); !strings.Contains(message, "out/tap-motion/nothing/tree-stop.json") {
		t.Fatalf("message %q", message)
	}
}
