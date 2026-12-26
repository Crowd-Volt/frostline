//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"image"
	"image/png"
	"io"
	"math/rand/v2"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
	"frostline/internal/metrolog"
)

// test_mcp_code_mode.py's broker routes, device scope and image budgets, against the Go broker; the worker cases run a script
// in a real contained worker (FROSTLINE_TEST_GORU). The MCP server itself is canon/go/api/mcp's.

// mcpToken is a delegated token with scopes, pinned to devices.
func mcpToken(scopes []any, devices ...any) runjson.Object {
	return runjson.Object{"name": "fixture", "hash": strings.Repeat("f", 64), "scopes": scopes, "devices": devices}
}

func mcpBroker(t *testing.T, caller Caller, device string, token runjson.Object, images bool) *Broker {
	t.Helper()
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "script", Device: device, Token: token, CaptureImages: images, State: t.TempDir()})
	if err != nil {
		t.Fatalf("NewBroker: %v", err)
	}
	return b
}

func mcpHandle(t *testing.T, b *Broker, envelope string) runjson.Object {
	t.Helper()
	req, err := runjson.Decode([]byte(envelope))
	if err != nil {
		t.Fatalf("decode %s: %v", envelope, err)
	}
	return b.HandleValue(context.Background(), req)
}

func TestBrokerFixedDeviceCommandsAndProjectedReplies(t *testing.T) {
	row := runjson.Object{"role": "app", "threads": 1, "path": "/secret", "device": "d2", "owner": "alice"}
	rows := make([]any, 65)
	for i := range rows {
		rows[i] = row
	}
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "devices": rows, "processes": rows, "run": "/secret", "state": "ready",
			"shutdown_resources": runjson.Object{"cleanup_verified": true}}
	}}
	b := mcpBroker(t, caller, "d2", nil, false)
	for _, c := range []struct {
		op, args string
		argv     []string
	}{
		{"up", `{"app": "alice/Demo", "minutes": 10}`, []string{"up", "--minutes", "10", "alice/Demo"}},
		{"down", `{}`, []string{"down"}},
		{"relaunch", `{}`, []string{"relaunch"}},
		{"device_list", `{}`, []string{"device", "list"}},
		{"device_rotate", `{"orientation": "face-up"}`, []string{"device", "rotate", "face-up"}},
		{"device_appearance", `{"style": "dark"}`, []string{"device", "appearance", "dark"}},
		{"inspect", `{}`, []string{"status"}},
	} {
		result := mcpHandle(t, b, `{"op": "`+c.op+`", "args": `+c.args+`}`)
		made := caller.made()
		if want := append([]string{"--json", "--device", "d2"}, c.argv...); len(made) == 0 || !slices.Equal(made[len(made)-1], want) {
			t.Errorf("%s: calls %q, want last %q", c.op, made, want)
		}
		if result["ok"] != true || strings.Contains(string(runjson.Encode(result)), "secret") {
			t.Errorf("%s: %s", c.op, runjson.Encode(result))
		}
		if devices, _ := result["devices"].([]any); c.op == "device_list" && (result["truncated"] != true || len(devices) != 64) {
			t.Errorf("device_list: truncated %v, %d rows", result["truncated"], len(devices))
		}
	}
}

// The design's d.up({queue: S}) (DESIGN-device-queue.md): an agent on a full team box waits its turn like the CLI's up --queue.
// One call has MaxCallS for the wait and the launch after the grant: a longer wait could only end in the call's
// timeout, which ends the run, never in the refusal the script can catch.
func TestBrokerUpWaitsInLineWhenAsked(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true, "state": "ready"} }}
	b := mcpBroker(t, caller, "d2", nil, false)
	if out := mcpHandle(t, b, `{"op": "up", "args": {"app": "alice/Demo", "queue": 240}}`); out["ok"] != true {
		t.Fatalf("queue 240: %v", out)
	}
	if made := caller.made(); len(made) != 1 || !slices.Equal(made[0], []string{"--json", "--device", "d2", "up", "--queue", "240", "alice/Demo"}) {
		t.Fatalf("calls %q", made)
	}
	for _, bad := range []string{"241", "300", "1800", "0", "-1", `"240"`, "true", "240.5"} {
		if out := mcpHandle(t, b, `{"op": "up", "args": {"app": "alice/Demo", "queue": `+bad+`}}`); out["ok"] != false {
			t.Errorf("queue %s: %v", bad, out)
		}
	}
	if made := caller.made(); len(made) != 1 {
		t.Fatalf("a refused queue reached the device: %q", made)
	}
	if out := mcpHandle(t, b, `{"op": "up", "args": {"app": "alice/Demo", "queue": 241}}`); !strings.Contains(runjson.Text(out["message"]), "up --queue") {
		t.Fatalf("a long queue does not say how to wait longer: %v", out)
	}
}

func TestBrokerRejectsFlagsPathsAndDeviceOverridesAndScrubsErrors(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "not-found", "message": "https://example.test/key?secret=fixture"}
	}}
	for _, c := range []struct{ op, args string }{
		{"up", `{"app": "--app"}`},
		{"up", `{"app": "../Demo.app"}`},
		{"up", `{"app": "alice/../../Demo.app"}`},
		{"up", `{"app": "Demo", "env": ["TOKEN=fixture"]}`},
		{"down", `{"all": true}`},
		{"snapshot", `{"timeout": 31}`},
		{"rotate", `{"orientation": "--force"}`},
		{"inspect", `{"device": "other"}`},
		{"relaunch", `{"app": "/tmp/x.app"}`},
	} {
		b := mcpBroker(t, caller, "", nil, false)
		if out := mcpHandle(t, b, `{"op": "`+c.op+`", "args": `+c.args+`}`); out["error"] != "usage" {
			t.Errorf("%s %s: %v", c.op, c.args, out)
		}
	}
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("a refused call reached the device: %q", made)
	}
	b := mcpBroker(t, caller, "", nil, false)
	result := mcpHandle(t, b, `{"op": "open_url", "args": {"url": "demo:fixture"}}`)
	outcome := b.Outcome()
	seen, _ := json.Marshal([]any{result, outcome.FirstFailed, outcome.Trace})
	if strings.Contains(string(seen), "fixture") {
		t.Fatalf("the URL reached the reply or the trace: %s", seen)
	}
}

func TestScopedDenialHasNoSideEffectAndDoesNotStopTheRun(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	b := mcpBroker(t, caller, "d2", mcpToken([]any{"drive"}, "d2"), false)
	result := mcpHandle(t, b, `{"op": "device", "args": {"path": "tap", "options": {"target": "--force"}}}`)
	if result["error"] != "scope" || !strings.Contains(runjson.Text(result["message"]), "permission") {
		t.Fatalf("tap --force: %v", result)
	}
	if len(caller.made()) != 0 || b.Outcome().FirstFailed != nil {
		t.Fatalf("a scoped denial had an effect: %q %v", caller.made(), b.Outcome().FirstFailed)
	}
	if out := mcpHandle(t, b, `{"op": "device", "args": {"path": "down", "options": {}}}`); out["ok"] != true {
		t.Fatalf("down after the denial: %v", out)
	}
}

func TestScopedDeviceBindingAndAdminPolicy(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}
	if out := mcpHandle(t, mcpBroker(t, caller, "other", mcpToken([]any{"drive"}, "d2"), false), `{"op": "down"}`); out["error"] != "scope" {
		t.Fatalf("drive token on another device: %v", out)
	}
	if len(caller.made()) != 0 {
		t.Fatalf("calls %q", caller.made())
	}
	if out := mcpHandle(t, mcpBroker(t, caller, "other", mcpToken([]any{"admin"}, "d2"), false), `{"op": "down"}`); out["ok"] != true {
		t.Fatalf("admin token: %v", out)
	}
	if len(caller.made()) != 1 {
		t.Fatalf("calls %q", caller.made())
	}
}

// mcpPNG is a PNG of w x h pixels from pixel bytes (RGBA), or noise when pixels is nil.
func mcpPNG(t *testing.T, w, h int, pixels []byte) []byte {
	t.Helper()
	img := image.NewNRGBA(image.Rect(0, 0, w, h))
	if pixels == nil {
		noise := rand.New(rand.NewPCG(1248, 0)) //nolint:gosec // a fixed test pattern
		for i := range img.Pix {
			img.Pix[i] = byte(noise.Uint32())
		}
	} else {
		for i := range img.Pix {
			img.Pix[i] = pixels[i%len(pixels)]
		}
	}
	var out bytes.Buffer
	if err := png.Encode(&out, img); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

// A picture too large is fitted, and data that is not a picture never replaces the text or reads a path.
func TestUnfitAndUntrustedPictureDataNeverReplacesTextOrReadsPaths(t *testing.T) {
	big := mcpPNG(t, 512, 512, nil)
	if len(big) <= maxRunImageBytes {
		t.Fatalf("the noise PNG is %d bytes, under the budget", len(big))
	}
	shots := []runjson.Object{
		{"ok": true, "rows": []any{runjson.Object{"label": "fitted"}}, "png_b64": base64.StdEncoding.EncodeToString(big)},
		{"ok": true, "rows": []any{runjson.Object{"label": "text only"}}, "png_b64": "invalid base64", "path": "/fake/private.png"},
		{"ok": true, "rows": []any{runjson.Object{"label": "missing"}}, "path": "/fake/private.png"},
	}
	var mu sync.Mutex
	next := 0
	caller := &fakeCaller{reply: func([]string) jsonValue {
		mu.Lock()
		defer mu.Unlock()
		next++
		return shots[next-1]
	}}
	b := mcpBroker(t, caller, "d2", nil, true)
	for _, want := range []struct {
		label    string
		attached bool
	}{{"fitted", true}, {"text only", false}, {"missing", false}} {
		observed := mcpHandle(t, b, `{"op": "look", "args": {"image": true}}`)
		rows, _ := observed["rows"].([]any)
		first, _ := rows[0].(map[string]any)
		_, path := observed["path"]
		_, inline := observed["png_b64"]
		if len(rows) == 0 || first["label"] != want.label || observed["image_attached"] != want.attached || path || inline {
			t.Errorf("%s: %s", want.label, runjson.Encode(observed))
		}
	}
	images := b.Outcome().Images
	if len(images) != 1 {
		t.Fatalf("%d images", len(images))
	}
	var block struct {
		Data string `json:"data"`
	}
	if err := json.Unmarshal(images[0], &block); err != nil {
		t.Fatal(err)
	}
	if data, err := base64.StdEncoding.DecodeString(block.Data); err != nil || len(data) > maxRunImageBytes {
		t.Fatalf("the fitted picture is %d bytes (%v)", len(data), err)
	}
}

// mcpDevice is a fake front for d2 that answers every inner call with reply(argv after --json --device d2) and keeps those argv.
type mcpDevice struct {
	places func(ctx context.Context, device string, log []byte) []byte // Env.Places
	own    func(ctx context.Context, device string) []metrolog.Own     // Env.Printed
	t      *testing.T
	reply  func(argv []string) runjson.Object
	other  func(argv []string) runjson.Object // answers a call for another phone or for none; nil: there is no such call
	calls  [][]string
	mu     sync.Mutex
}

func (d *mcpDevice) front(_ context.Context, argv, _ []string, _ []byte, stdout io.Writer) int {
	if len(argv) >= 2 && argv[0] == "_dispatch" && argv[1] == "--" {
		argv = argv[2:]
	}
	if len(argv) < 4 || !slices.Equal(argv[:3], []string{"--json", "--device", "d2"}) {
		if d.other != nil {
			_, _ = stdout.Write(append(runjson.Encode(d.other(argv)), '\n'))
			return 0
		}
		d.t.Errorf("a call not for d2: %q", argv)
		return 2
	}
	d.mu.Lock()
	d.calls = append(d.calls, slices.Clone(argv[3:]))
	d.mu.Unlock()
	_, _ = stdout.Write(append(runjson.Encode(d.reply(argv[3:])), '\n'))
	return 0
}

func (d *mcpDevice) made() [][]string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.calls)
}

// mcpRun runs script on d2 as execute's run does (frostline run - --mcp-images when images), in the real worker.
func mcpRun(t *testing.T, script string, token runjson.Object, images bool, device *mcpDevice) runjson.Object {
	t.Helper()
	return mcpRunOn(t, script, token, images, device, nil)
}

// mcpRunWith is mcpRun with the log that Metro writes for a device's app.
func mcpRunWith(t *testing.T, script string, device *mcpDevice, console func(context.Context, string) metrolog.Source) runjson.Object {
	t.Helper()
	return mcpRunOn(t, script, nil, false, device, console)
}

func mcpRunOn(t *testing.T, script string, token runjson.Object, images bool, device *mcpDevice, console func(context.Context, string) metrolog.Source) runjson.Object {
	t.Helper()
	goru := hdWorker(t)
	state := t.TempDir()
	env := &Env{
		Take:      func(_ context.Context, prelude string) (*Worker, error) { return Start(goru, prelude) },
		DevicesUp: func() int { return 1 },
		Exec:      &Exec{Front: device.front},
		Checked:   NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { return []byte(`{"reply": {}}`), nil }),
		State:     state,
		Policy:    filepath.Join(state, "no-policy"),
		Console:   console,
		Printed:   device.own,
		Places:    device.places,
	}
	return Run(context.Background(), env, &Request{Script: script, Lang: "js", Device: "d2", Timeout: 60, OutTokens: DefaultOutTokens,
		CaptureImages: images, Token: token})
}

func TestExecuteAttachesThreeBoundedImagesAndKeepsTextSmall(t *testing.T) {
	shot := mcpPNG(t, 4, 4, []byte{230, 20, 60, 255})
	device := &mcpDevice{t: t, reply: func(argv []string) runjson.Object {
		reply := runjson.Object{"ok": true, "labels": []any{}, "path": "/box/look.png"}
		if slices.Contains(argv, "--inline-png") {
			reply["png_b64"] = base64.StdEncoding.EncodeToString(shot)
		}
		return reply
	}}
	result := mcpRun(t, `
		const attached = [];
		for (let i = 0; i < 4; i++) {
			const seen = d.look({image: true});
			attached.push(seen.image_attached ? true : seen.image_reason);
		}
		attached.push(d.look().ok);
		console.log(JSON.stringify(attached));
	`, nil, true, device)
	if result["ok"] != true {
		t.Fatalf("run %s", runjson.Encode(result))
	}
	if got := strings.TrimSpace(runjson.Text(result["stdout"])); got != `[true,true,true,"`+imageInFile+`",true]` {
		t.Fatalf("stdout %q", got)
	}
	var inline []bool
	for _, argv := range device.made() {
		inline = append(inline, slices.Contains(argv, "--inline-png"))
	}
	if !slices.Equal(inline, []bool{true, true, true, true, false}) {
		t.Fatalf("--inline-png per call %v", inline)
	}
	blocks, _ := result["_images"].([]any)
	if len(blocks) != 3 {
		t.Fatalf("%d images: %s", len(blocks), runjson.Encode(result))
	}
	for _, raw := range blocks {
		block, _ := raw.(map[string]any)
		data, err := base64.StdEncoding.DecodeString(runjson.Text(block["data"]))
		if block["type"] != "image" || block["mimeType"] != "image/png" || err != nil || !bytes.Equal(data, shot) {
			t.Errorf("image block %v %v", block["type"], block["mimeType"])
		}
	}
}

func TestScopedExecutePermitsTheOwnedDeviceFlowAndResumesAfterRefusals(t *testing.T) {
	device := &mcpDevice{t: t, reply: func([]string) runjson.Object { return runjson.Object{"ok": true, "state": "ready", "rows": []any{}} }}
	result := mcpRun(t, `
		const up = d.up({app: 'Settings'});
		const look = d.look();
		let denied;
		try { d.state.rm({name: 'fixture'}); }   // an admin-scope operation
		catch (e) { denied = {ok: e.reply.ok, error: e.code, message: e.message}; }
		const tap = d.tap({x: 10, y: 20});
		const down = d.down();
		console.log(JSON.stringify([up.ok, look.ok, denied, tap.ok, down.ok]));
	`, mcpToken([]any{"drive"}, "d2"), false, device)
	if result["ok"] != true {
		t.Fatalf("run %s", runjson.Encode(result))
	}
	var got []any
	if err := json.Unmarshal([]byte(strings.TrimSpace(runjson.Text(result["stdout"]))), &got); err != nil || len(got) != 5 {
		t.Fatalf("stdout %q (%v)", result["stdout"], err)
	}
	denial, _ := got[2].(map[string]any)
	if got[0] != true || got[1] != true || got[3] != true || got[4] != true || denial["ok"] != false || denial["error"] != "scope" ||
		!strings.HasPrefix(runjson.Text(denial["message"]), "state-rm requires admin permission. This token holds drive.") {
		t.Fatalf("results %v", got)
	}
	var verbs []string
	for _, argv := range device.made() {
		verbs = append(verbs, argv[0])
	}
	if !slices.Equal(verbs, []string{"up", "look", "tap", "down"}) {
		t.Fatalf("calls %v", verbs)
	}
}

func TestFlHelperPropagatesAScopeDenialAsATypedError(t *testing.T) {
	device := &mcpDevice{t: t, reply: func(argv []string) runjson.Object {
		t.Errorf("the denied helper reached the device: %q", argv)
		return runjson.Object{"ok": true}
	}}
	result := mcpRun(t, `try { fl.snapshot() } catch (e) { console.log(JSON.stringify({error: e.code, name: e.name})) } console.log("continued")`,
		mcpToken([]any{"install"}, "d2"), false, device)
	if result["ok"] != true {
		t.Fatalf("run %s", runjson.Encode(result))
	}
	lines := strings.Split(strings.TrimSpace(runjson.Text(result["stdout"])), "\n")
	if len(lines) != 2 || !strings.Contains(lines[0], `"error":"scope"`) || lines[1] != "continued" {
		t.Fatalf("stdout %q", result["stdout"])
	}
}
