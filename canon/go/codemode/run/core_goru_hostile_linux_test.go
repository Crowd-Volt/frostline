//go:build linux

package run

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
)

// test_goru_broker_containment (REVIEW-goru-jail), broker half: hostile envelopes a delegated token's script can send, and the
// refusal each must get. Each case asserts the refusal AND that no inner CLI call ran (the CLI runs as the member, unconfined:
// an argv that reaches it is the escape). PipedFlow's cases are runpolicy's TestFlowFileReferenceIsRefusedWhereverItHides,
// test_absolute_paths_name_a_file_in_the_area is runverbs' TestAbsolutePathsNameAFileInTheArea.

const hdPinned = "u1000-lap1"

type hdHostile struct {
	broker *Broker
	cli    *hdDevice
	rec    runjson.Object
	reply  runjson.Object
	state  string
	spool  string
	area   string
}

func hdHostileFor(t *testing.T, scopes ...string) *hdHostile {
	t.Helper()
	root := t.TempDir()
	h := &hdHostile{state: filepath.Join(root, "frostline"), spool: filepath.Join(root, "spool"), reply: runjson.Object{"ok": true, "cmd": "x"}}
	t.Setenv("XDG_STATE_HOME", root)
	t.Setenv("FROSTLINE_JOURNAL", filepath.Join(root, "j.jsonl"))
	t.Setenv("FROSTLINE_SERVE_SPOOL", h.spool)
	t.Setenv("FROSTLINE_SERVE_HOME", filepath.Join(root, "conf"))
	t.Setenv("FROSTLINE_SESSION", "")
	if err := os.MkdirAll(h.state, 0o700); err != nil {
		t.Fatal(err)
	}
	list := make([]any, len(scopes))
	for i, s := range scopes {
		list[i] = s
	}
	h.rec = runjson.Object{"scopes": list, "devices": []any{hdPinned}, "name": "ci", "hash": strings.Repeat("c", 64)}
	h.cli = &hdDevice{reply: func([]string) jsonValue { return runjson.Clone(h.reply) }}
	h.broker = hdBroker(t, h.cli, BrokerOptions{Device: hdPinned, Token: h.rec, State: h.state})
	area, err := runpolicy.Area(h.rec)
	if err != nil {
		t.Fatal(err)
	}
	if h.area, err = filepath.EvalSymlinks(area); err != nil {
		t.Fatal(err)
	}
	return h
}

func (h *hdHostile) call(t *testing.T, path string, device any, options runjson.Object) runjson.Object {
	t.Helper()
	if options == nil {
		options = runjson.Object{}
	}
	args := runjson.Object{"path": path, "options": options}
	if device != nil {
		args["device"] = device
	}
	return h.broker.HandleValue(context.Background(), runjson.Object{"op": "device", "args": args})
}

func (h *hdHostile) refused(t *testing.T, what string, reply runjson.Object) {
	t.Helper()
	if runjson.Truthy(reply["ok"]) {
		t.Errorf("%s answered %v", what, reply)
	}
	if made := h.cli.made(); len(made) != 0 {
		t.Errorf("%s: an inner CLI call ran: %q", what, made)
	}
	h.cli.mu.Lock()
	h.cli.calls = nil
	h.cli.mu.Unlock()
}

// The cases every scope gets (Hostile, and HostileInstall, which inherits them).
func hdHostileCommon(t *testing.T, scope string) {
	t.Run("d.on another device is refused", func(t *testing.T) {
		h := hdHostileFor(t, scope)
		for _, name := range []string{"lap2", "u1000-lap2", "u1001-lap1", "bob", "d1"} {
			h.refused(t, name, h.call(t, "logs", name, runjson.Object{"tail": 5}))
		}
	})
	t.Run("d.on invalid names are refused", func(t *testing.T) {
		h := hdHostileFor(t, scope)
		for _, name := range []any{"../lap1", "lap1 --all", "-x", strings.Repeat("a", 41), "", hdSeven(), nil} {
			args := runjson.Object{"path": "logs", "options": runjson.Object{}, "device": name}
			h.refused(t, runjson.Text(name), h.broker.HandleValue(context.Background(), runjson.Object{"op": "device", "args": args}))
		}
	})
	t.Run("d.on maps like the core", func(t *testing.T) { // finding 2: the CLI gets the exact pinned name
		h := hdHostileFor(t, scope)
		h.call(t, "logs", "lap1", runjson.Object{"tail": 5})
		for _, argv := range h.cli.made() {
			for i, word := range argv {
				if word == "--device" && (i+1 >= len(argv) || argv[i+1] != hdPinned) {
					t.Errorf("the CLI got another device: %q", argv)
				}
			}
		}
	})
	t.Run("unknown operations end the run", func(t *testing.T) {
		for _, request := range []string{
			`{"op": "exec", "args": {}}`,
			`{"op": "device", "args": {"path": "__proto__", "options": {}}}`,
			`{"op": "device", "args": {"path": "on", "options": {"name": "x"}}}`,
			`{"op": "device", "args": {"path": "logs", "options": {}, "extra": 1}}`,
			`{"op": "tap", "args": {"x": 1, "y": 1}, "smuggled": true}`,
			`[]`, `"x"`, `null`,
		} {
			h := hdHostileFor(t, scope)
			h.refused(t, request, hdHandle(t, h.broker, request))
			if h.broker.Outcome().FirstFailed == nil {
				t.Errorf("%s: a malformed envelope must end the run", request)
			}
		}
	})
	t.Run("paths stay in the token area", func(t *testing.T) {
		h := hdHostileFor(t, scope)
		outside := filepath.Join(t.TempDir(), "outside")
		if err := os.Mkdir(outside, 0o700); err != nil {
			t.Fatal(err)
		}
		workspace, err := runverbs.Workspace(runverbs.Area{Root: h.area})
		if err != nil {
			t.Fatal(err)
		}
		if err = os.Symlink(outside, filepath.Join(workspace, "link")); err != nil {
			t.Fatal(err)
		}
		for _, output := range []string{"out/../../x", "../x", "out/.artifacts/x", "out/.code/x", "out/link/x", "~/x", "-x", "out/" + strings.Repeat("a", 240)} {
			h.refused(t, output, h.call(t, "motion.stop", nil, runjson.Object{"output": output}))
		}
		if entries, _ := os.ReadDir(outside); len(entries) != 0 {
			t.Fatalf("a file was written outside the area: %v", entries)
		}
	})
	t.Run("artifacts cannot name another area", func(t *testing.T) {
		h := hdHostileFor(t, scope)
		for _, id := range []any{"../ci2/out/.artifacts/" + strings.Repeat("0", 32), strings.Repeat("0", 32) + "/../x", "/etc/passwd", strings.Repeat("0", 31), hdSeven()} {
			reply := h.broker.HandleValue(context.Background(), runjson.Object{"op": "artifacts", "args": runjson.Object{"action": "read", "id": id}})
			h.refused(t, runjson.Text(id), reply)
		}
	})
	t.Run("pinned token area is not the member area", func(t *testing.T) { // B1 (REVIEW-1712b-1716-1650) and finding 1
		h := hdHostileFor(t, scope)
		root, err := runverbs.ArtifactRoot(h.rec, h.state)
		if err != nil {
			t.Fatal(err)
		}
		member := filepath.Join(h.state, "code-mode-files")
		spool, _ := filepath.EvalSymlinks(h.spool)
		if root == member || filepath.Dir(root) != spool {
			t.Fatalf("the token's root %s, want an area under %s and not %s", root, spool, member)
		}
		nameless := runjson.Object{"scopes": h.rec["scopes"], "devices": h.rec["devices"]}
		if _, err = runverbs.ArtifactRoot(nameless, h.state); err == nil {
			t.Fatal("a scoped authority without name and hash got an area")
		}
		if _, err = NewBroker(&BrokerOptions{Caller: h.cli, Token: nameless, RunID: "h", Device: hdPinned}); err == nil {
			t.Fatal("a scoped authority without name and hash got a broker")
		}
	})
	t.Run("net probe refuses bad urls before the cli", func(t *testing.T) {
		h := hdHostileFor(t, scope)
		for _, url := range []string{"http://exa mple.com/", "http://" + strings.Repeat("a", 300) + ".com/"} {
			h.refused(t, url, h.call(t, "net.probe", nil, runjson.Object{"url": url}))
		}
	})
	t.Run("call budget ends the run", func(t *testing.T) {
		h := hdHostileFor(t, scope)
		h.reply = runjson.Object{"ok": true, "cmd": "logs", "source": "js", "cursor": "0:0:0", "lines": []any{}, "truncated": false}
		h.broker.opts.MaxCalls = 3
		for range 3 {
			h.call(t, "logs", nil, nil)
		}
		if got := h.call(t, "logs", nil, nil)["error"]; got != "call-limit" {
			t.Fatalf("the fourth call: %v", got)
		}
		if got := h.call(t, "logs", nil, nil)["error"]; got != "run-stopped" {
			t.Fatalf("the fifth call: %v", got)
		}
	})
}

func hdSeven() any { return json.Number("7") }

func TestGoruHostileDrive(t *testing.T) {
	hdHostileCommon(t, "drive")
	t.Run("device list shows only the pinned device", func(t *testing.T) {
		h := hdHostileFor(t, "drive")
		h.reply = runjson.Object{"ok": true, "cmd": "devices", "devices": []any{
			runjson.Object{"device": hdPinned}, runjson.Object{"device": "u1000-lap2"}, runjson.Object{"device": "bob"}}}
		reply := h.call(t, "device.list", nil, nil)
		rows, _ := reply["devices"].([]any)
		if len(rows) != 1 || rows[0].(map[string]any)["device"] != hdPinned { //nolint:forcetypeassert // a test's own reply
			t.Fatalf("device.list = %v", reply)
		}
	})
	t.Run("admin only verbs and options are refused", func(t *testing.T) {
		h := hdHostileFor(t, "drive")
		for _, c := range []struct {
			options runjson.Object
			path    string
		}{
			{runjson.Object{"certificate": "out/c.pem"}, "device.trustAddRoot"},
			{runjson.Object{"project": "out/p"}, "test.xctest"},
			{runjson.Object{"app": "Demo", "from": "x"}, "up"},
			{runjson.Object{"app": "Demo", "source": "out/a"}, "state.push"},
		} {
			h.refused(t, c.path, h.call(t, c.path, nil, c.options))
		}
	})
}

func TestGoruHostileInstall(t *testing.T) {
	hdHostileCommon(t, "install")
	t.Run("push file sources stay in the area", func(t *testing.T) {
		h := hdHostileFor(t, "install")
		for _, source := range []string{"../../.ssh/id_ed25519", "out/../../../etc/shadow", "~/.ssh/id_ed25519", "-rf"} {
			h.refused(t, source, h.call(t, "state.push", nil, runjson.Object{"app": "Demo", "source": source}))
		}
	})
	t.Run("device list needs drive", func(t *testing.T) {
		h := hdHostileFor(t, "install")
		h.refused(t, "device.list", h.call(t, "device.list", nil, nil))
	})
	t.Run("admin only verbs and options are refused", func(t *testing.T) {
		h := hdHostileFor(t, "install")
		h.refused(t, "trustAddRoot", h.call(t, "device.trustAddRoot", nil, runjson.Object{"certificate": "out/c.pem"}))
		h.refused(t, "up", h.call(t, "up", nil, runjson.Object{"app": "Demo"}))
	})
}
