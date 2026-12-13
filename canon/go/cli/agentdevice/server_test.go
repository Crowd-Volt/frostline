package agentdevice

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
)

// testSecret is a fixed fake secret: no fixture or test holds a real one.
const testSecret = "fake-adapter-secret-for-tests" // #nosec G101 -- a fake, for tests

type rig struct {
	core     *fakeCore
	adapter  *Adapter
	client   *http.Client
	fatalErr error
	base     string
	host     string
	refused  []error
	mu       sync.Mutex
}

func newRig(t *testing.T, admit Admitter) *rig {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	r := &rig{core: &fakeCore{}, host: listener.Addr().String(), client: &http.Client{Timeout: 10 * time.Second}}
	r.base = "http://" + r.host
	r.adapter = NewAdapter(r.core, "d1", nil, func(err error) { r.mu.Lock(); r.fatalErr = err; r.mu.Unlock() })
	if admit == nil {
		admit = func(net.Conn, string) error { return nil }
	}
	refused := func(err error) { r.mu.Lock(); r.refused = append(r.refused, err); r.mu.Unlock() }
	srv := &server{adapter: r.adapter, admit: admit, refused: refused, secret: testSecret, host: r.host, instance: "instance-1",
		version: daemonVersion("4.38.30")}
	hs := srv.httpServer()
	go func() {
		_ = hs.Serve(newAdmitListener(listener, admit, testSecret, refused))
	}()
	t.Cleanup(func() {
		// A server whose connections cannot close (a slot never given back) fails the test here, not at go test's timeout.
		closed := make(chan struct{})
		go func() { _ = hs.Close(); close(closed) }()
		select {
		case <-closed:
		case <-time.After(10 * time.Second):
			t.Error("the adapter's server did not close in 10 s")
		}
	})
	return r
}

func authed(h http.Header) http.Header {
	h.Set("Authorization", "Bearer "+testSecret)
	h.Set("x-agent-device-token", testSecret)
	return h
}

// httpResult is what a test reads of a response, read whole and closed.
type httpResult struct {
	Header     http.Header
	StatusCode int
	Close      bool
}

func (r *rig) do(t *testing.T, method, path string, body []byte, h http.Header, edit func(*http.Request)) (httpResult, []byte) {
	t.Helper()
	req, err := http.NewRequestWithContext(t.Context(), method, r.base+path, bytes.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	if h != nil {
		req.Header = h
	}
	if edit != nil {
		edit(req)
	}
	resp, err := r.client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	out, _ := io.ReadAll(resp.Body)
	_ = resp.Body.Close()
	return httpResult{Header: resp.Header, StatusCode: resp.StatusCode, Close: resp.Close}, out
}

// at walks decoded JSON by map keys and slice indexes; nil where a step is missing.
func at(v any, path ...any) any {
	for _, step := range path {
		switch k := step.(type) {
		case string:
			m, _ := v.(map[string]any)
			v = m[k]
		case int:
			items, _ := v.([]any)
			if k < 0 || k >= len(items) {
				return nil
			}
			v = items[k]
		}
	}
	return v
}

func str(v any) string  { s, _ := v.(string); return s }
func num(v any) float64 { f, _ := v.(float64); return f }
func list(v any) []any  { items, _ := v.([]any); return items }

type rpcAnswer struct {
	Result *struct {
		Data map[string]any `json:"data"`
		OK   bool           `json:"ok"`
	} `json:"result"`
	Error *struct {
		Data struct {
			Details map[string]any `json:"details"`
			Code    string         `json:"code"`
			Message string         `json:"message"`
		} `json:"data"`
		Message string `json:"message"`
		Code    int    `json:"code"`
	} `json:"error"`
	status int
}

func (r *rig) command(t *testing.T, command string, positionals []string, flags map[string]any) rpcAnswer {
	t.Helper()
	return r.method(t, "agent_device.command", map[string]any{"session": "default", "command": command, "positionals": positionals,
		"flags": flags, "meta": map[string]any{"requestId": "r1"}, "token": testSecret}, nil)
}

func (r *rig) method(t *testing.T, method string, params any, h http.Header) rpcAnswer {
	t.Helper()
	body, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": "req-1", "method": method, "params": params})
	if h == nil {
		h = http.Header{}
	}
	h.Set("Content-Type", "application/json")
	resp, out := r.do(t, http.MethodPost, "/rpc", body, authed(h), nil)
	var a rpcAnswer
	if err := json.Unmarshal(out, &a); err != nil {
		t.Fatalf("reply %d is not JSON: %s", resp.StatusCode, out)
	}
	a.status = resp.StatusCode
	return a
}

func (a *rpcAnswer) code() string {
	if a.Error == nil {
		return ""
	}
	return a.Error.Data.Code
}

func TestHealthNeedsTheSecretAndSaysProtocol3(t *testing.T) {
	r := newRig(t, nil)
	resp, _ := r.do(t, http.MethodGet, "/health", nil, http.Header{}, nil)
	if resp.StatusCode != http.StatusUnauthorized || !resp.Close {
		t.Fatalf("no secret: %d close=%v, want 401 and the connection closed", resp.StatusCode, resp.Close)
	}
	resp, out := r.do(t, http.MethodGet, "/health", nil, authed(http.Header{}), nil)
	var h map[string]any
	_ = json.Unmarshal(out, &h)
	if resp.StatusCode != 200 || h["rpcProtocolVersion"] != float64(3) || h["instanceId"] != "instance-1" || !semverPattern.MatchString(str(h["version"])) {
		t.Fatalf("health = %d %s", resp.StatusCode, out)
	}
}

func TestRequestGuards(t *testing.T) {
	r := newRig(t, nil)
	cases := []struct {
		edit   func(*http.Request)
		header http.Header
		name   string
		path   string
		want   int
	}{
		{name: "wrong secret", path: "/health", header: http.Header{"Authorization": {"Bearer nope"}}, want: 401},
		{name: "bearer and token disagree", path: "/health", header: http.Header{"Authorization": {"Bearer " + testSecret}, "X-Agent-Device-Token": {"nope"}}, want: 401},
		{name: "browser origin", path: "/health", header: authed(http.Header{"Origin": {"https://example.com"}}), want: 403},
		{name: "fetch metadata", path: "/health", header: authed(http.Header{"Sec-Fetch-Site": {"cross-site"}}), want: 403},
		{name: "localhost host", path: "/health", header: authed(http.Header{}), want: 421, edit: func(q *http.Request) { q.Host = "localhost:" + strings.Split(r.host, ":")[1] }},
		{name: "other host", path: "/health", header: authed(http.Header{}), want: 421, edit: func(q *http.Request) { q.Host = "evil.example" }},
		{name: "other instance", path: "/health", header: authed(http.Header{"X-Agent-Device-Instance": {"other"}}), want: 409},
		{name: "upload", path: "/upload", header: authed(http.Header{}), want: 404},
		{name: "upload ticket", path: "/upload/ticket", header: authed(http.Header{}), want: 404},
		{name: "diagnostics", path: "/sessions/default/diagnostics", header: authed(http.Header{}), want: 404},
		{name: "unknown artifact", path: "/artifacts/00000000000000000000000000000000", header: authed(http.Header{}), want: 404},
		{name: "artifact without secret", path: "/artifacts/00000000000000000000000000000000", header: http.Header{}, want: 401},
		{name: "oversized header", path: "/health", header: authed(http.Header{"X-Pad": {strings.Repeat("a", 20<<10)}}), want: 431},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			resp, out := r.do(t, http.MethodGet, c.path, nil, c.header, c.edit)
			if resp.StatusCode != c.want {
				t.Fatalf("status %d, want %d: %s", resp.StatusCode, c.want, out)
			}
			if bytes.Contains(out, []byte(testSecret)) {
				t.Fatalf("a refusal carries the secret: %s", out)
			}
		})
	}
	if calls := r.core.Calls(); len(calls) != 0 {
		t.Fatalf("refused requests reached the core: %v", calls)
	}
}

func TestChunkedRefusedBeforeAuth(t *testing.T) {
	r := newRig(t, nil)
	resp, _ := r.do(t, http.MethodPost, "/rpc", []byte(`{}`), http.Header{}, func(q *http.Request) {
		q.ContentLength, q.TransferEncoding = -1, []string{"chunked"}
	})
	if resp.StatusCode != http.StatusLengthRequired {
		t.Fatalf("chunked: %d, want 411", resp.StatusCode)
	}
}

func TestCheckedRouteNeedsProtocolHeader(t *testing.T) {
	r := newRig(t, nil)
	body := []byte(`{"jsonrpc":"2.0","id":"1","method":"agent_device.command","params":{"command":"devices"}}`)
	for value, refusal := range map[string]string{"": "protocol-missing", "2": "protocol-mismatch"} {
		h := authed(http.Header{})
		if value != "" {
			h.Set("x-agent-device-rpc-protocol", value)
		}
		resp, _ := r.do(t, http.MethodPost, "/rpc/checked", body, h, nil)
		if resp.StatusCode != 409 || resp.Header.Get("x-agent-device-refusal") != refusal {
			t.Fatalf("protocol %q: %d %q", value, resp.StatusCode, resp.Header.Get("x-agent-device-refusal"))
		}
	}
	h := authed(http.Header{"X-Agent-Device-Rpc-Protocol": {"3"}})
	if resp, out := r.do(t, http.MethodPost, "/rpc/checked", body, h, nil); resp.StatusCode != 200 {
		t.Fatalf("protocol 3: %d %s", resp.StatusCode, out)
	}
}

// refusedCommands are agent-device commands slice 1 does not serve; with supported they make the table every command
// name is checked against.
var refusedCommands = []string{"install", "reinstall", "install_from_source", "apps", "boot", "push", "record", "logs", "network", "perf",
	"trace", "longpress", "swipe", "pinch", "alert", "settings", "clipboard", "keyboard", "batch", "replay", "runtime", "find", "get", "is",
	"wait", "appstate", "react-devtools", "upload", "diagnostics", "release_materialized_paths", "", "../open", "OPEN"}

func TestEveryCommandOutsideSupportedIsRefusedWithoutACoreCall(t *testing.T) {
	for _, name := range supported {
		if handlerFor(name) == nil {
			t.Fatalf("supported command %q has no handler", name)
		}
	}
	r := newRig(t, nil)
	for _, name := range refusedCommands {
		if slices.Contains(supported, name) || handlerFor(name) != nil {
			t.Fatalf("%q is served but listed as refused", name)
		}
		a := r.command(t, name, []string{"/tmp/x"}, nil)
		if a.code() != codeUnsupported {
			t.Fatalf("%q: %+v, want UNSUPPORTED_OPERATION", name, a.Error)
		}
	}
	for _, method := range []string{"agent_device.install_from_source", "agent-device.install_from_source", "agent_device.release_materialized_paths",
		"agent-device.release_materialized_paths", "agent_device.upload", "agent_device.anything"} {
		a := r.method(t, method, map[string]any{"path": "/etc/passwd"}, nil)
		if a.code() != codeUnsupported {
			t.Fatalf("method %q: %+v, want UNSUPPORTED_OPERATION", method, a.Error)
		}
	}
	if calls := r.core.Calls(); len(calls) != 0 {
		t.Fatalf("refused commands reached the core: %v", calls)
	}
}

func TestOpenRefusesPathsAndOptionsWithoutACoreCall(t *testing.T) {
	r := newRig(t, nil)
	for _, name := range []string{"./Foo.app", "/tmp/x", "../", "..", "a/../b", "--help", "-x", "Foo.app", "https://example.com", "x:y", " Hello", ""} {
		if a := r.command(t, "open", []string{name}, nil); a.code() != codeInvalidArgs {
			t.Fatalf("open %q: %+v, want INVALID_ARGS", name, a.Error)
		}
	}
	if a := r.command(t, "open", []string{"Hello", "myapp://x"}, nil); a.code() != codeInvalidArgs {
		t.Fatalf("open with a URL: %+v", a.Error)
	}
	if calls := r.core.Calls(); len(calls) != 0 {
		t.Fatalf("refused opens reached the core: %v", calls)
	}
}

func TestOpenPassesTheCatalogBundleID(t *testing.T) {
	r := newRig(t, nil)
	a := r.command(t, "open", []string{"Hello"}, map[string]any{"platform": "ios"})
	if a.Result == nil || a.Result.Data["appBundleId"] != "com.example.hello" || a.Result.Data["appName"] != "Hello" {
		t.Fatalf("open: %+v %+v", a.Result, a.Error)
	}
	calls := r.core.Calls()
	if !slices.Contains(calls, `up {"target":"com.example.hello"}`) {
		t.Fatalf("up was not called with the exact bundle id: %v", calls)
	}
	if a := r.command(t, "open", []string{"Nope"}, nil); a.Error == nil || a.Error.Data.Details["reason"] != "app_not_found" {
		t.Fatalf("unknown app: %+v", a.Error)
	}
	// The device already runs Hello: a second open takes it as it is, with no second up (the core refuses one).
	before := len(r.core.Calls())
	if a := r.command(t, "open", []string{"Hello"}, nil); a.Result == nil || a.Result.Data["appBundleId"] != "com.example.hello" {
		t.Fatalf("open of the running app: %+v %+v", a.Result, a.Error)
	}
	if calls := r.core.Calls()[before:]; slices.ContainsFunc(calls, func(c string) bool { return strings.HasPrefix(c, "up ") }) {
		t.Fatalf("open of the running app called up: %v", calls)
	}
	// Another app is refused by the core's own up, and the refusal reaches the client.
	if a := r.command(t, "open", []string{"Settings"}, nil); a.code() != codeFailed || !strings.Contains(a.Error.Message, "already running") {
		t.Fatalf("open of another app: %+v %+v", a.Result, a.Error)
	}
}

func TestDevicesBootedFollowsTheCore(t *testing.T) {
	r := newRig(t, nil)
	devices := func() any {
		a := r.command(t, "devices", nil, nil)
		return at(a.Result.Data["devices"], 0, "booted")
	}
	if b := devices(); b != false {
		t.Fatalf("booted before up: %v", b)
	}
	r.command(t, "open", []string{"Hello"}, nil)
	if b := devices(); b != true {
		t.Fatalf("booted after up: %v", b)
	}
	// A status that fails is the failure, not a device that is not booted.
	r.core.mu.Lock()
	r.core.refuse = "status"
	r.core.mu.Unlock()
	if a := r.command(t, "devices", nil, nil); a.code() != codeFailed {
		t.Fatalf("devices on a failed status: %+v %+v", a.Result, a.Error)
	}
}

// A refill standby booting on the device is not the caller's device: devices and capabilities say not booted, and open of its app
// calls up (which claims it) rather than taking it as running.
func TestAnUnclaimedStandbyIsNotBooted(t *testing.T) {
	r := newRig(t, nil)
	r.core.mu.Lock()
	r.core.app, r.core.standby = "com.example.hello", true
	r.core.mu.Unlock()
	if a := r.command(t, "devices", nil, nil); a.Result == nil || at(a.Result.Data["devices"], 0, "booted") != false {
		t.Fatalf("devices on a standby: %+v %+v", a.Result, a.Error)
	}
	if a := r.command(t, "capabilities", nil, nil); a.Result == nil || at(a.Result.Data, "device", "booted") != false {
		t.Fatalf("capabilities on a standby: %+v %+v", a.Result, a.Error)
	}
	before := len(r.core.Calls())
	if a := r.command(t, "open", []string{"Hello"}, nil); a.Error != nil {
		t.Fatalf("open on a standby: %+v", a.Error)
	}
	if calls := r.core.Calls()[before:]; !slices.Contains(calls, `up {"target":"com.example.hello"}`) {
		t.Fatalf("open on a standby did not call up: %v", calls)
	}
	if a := r.command(t, "devices", nil, nil); at(a.Result.Data["devices"], 0, "booted") != true {
		t.Fatalf("devices after the claim: %+v %+v", a.Result, a.Error)
	}
}

func TestRefsInBothSpellingsReachTheCoreAsItsOwn(t *testing.T) {
	r := newRig(t, nil)
	if a := r.command(t, "press", []string{"@e2"}, nil); a.Error == nil || a.Error.Data.Details["reason"] != "ref_frame_missing" {
		t.Fatalf("bare ref before a snapshot: %+v", a.Error)
	}
	for _, spelling := range []string{"@e3~s%d", "@e3-s%d", "@e3", "e3"} {
		snap := r.command(t, "snapshot", nil, map[string]any{"snapshotInteractiveOnly": true})
		gen := uint64(num(snap.Result.Data["refsGeneration"]))
		ref := strings.Replace(spelling, "%d", jsonNumber(gen), 1)
		if a := r.command(t, "press", []string{ref}, nil); a.Result == nil || a.Result.Data["ref"] != "e3" {
			t.Fatalf("press %s: %+v", ref, a.Error)
		}
		calls := r.core.Calls()
		want := `tap {"x":"@e3~s` + jsonNumber(gen) + `"}`
		if calls[len(calls)-1] != want {
			t.Fatalf("press %s called %s, want %s", ref, calls[len(calls)-1], want)
		}
	}
	// A pinned ref from an older frame is refused by the core, and the client hears ref_frame_expired.
	snap := r.command(t, "snapshot", nil, nil)
	gen := uint64(num(snap.Result.Data["refsGeneration"]))
	a := r.command(t, "press", []string{"@e3-s" + jsonNumber(gen-1)}, nil)
	if a.Error == nil || a.Error.Data.Code != codeInvalidArgs || a.Error.Data.Details["reason"] != "ref_frame_expired" || a.status != 400 || a.Error.Code != -32602 {
		t.Fatalf("stale ref: %d %+v", a.status, a.Error)
	}
}

func TestRefBoundsAreTheCores(t *testing.T) {
	for ref, want := range map[string]uint64{"@e3~s120970255197994": 120970255197994, "e9999-s9007199254740990": 9007199254740990, "@e1": 0} {
		if r, ok := parseRef(ref); !ok || r.generation != want {
			t.Fatalf("parseRef(%s) = %+v %v", ref, r, ok)
		}
	}
	for _, ref := range []string{"@e10000", "@e1~s9007199254740991", "@e1~s12345678901234567", "@e0", "@e1~s0", "@e1~g5"} {
		if _, ok := parseRef(ref); ok {
			t.Fatalf("parseRef(%s) accepted", ref)
		}
	}
	if base, gen, ok := splitCoreRef("@e12~s120970255197993"); !ok || base != "e12" || gen != 120970255197993 {
		t.Fatalf("splitCoreRef: %s %d %v", base, gen, ok)
	}
	if _, _, ok := splitCoreRef("@e1~s9007199254740991"); ok {
		t.Fatal("splitCoreRef accepted a generation past the core's bound")
	}
}

func TestBareRefOutlivesAStaleTapOnTheSameScreen(t *testing.T) {
	r := newRig(t, nil)
	first := r.command(t, "snapshot", nil, nil)
	r.command(t, "snapshot", nil, nil)
	old := "@e3-s" + jsonNumber(uint64(num(first.Result.Data["refsGeneration"])))
	if a := r.command(t, "press", []string{old}, nil); a.Error == nil || a.Error.Data.Details["reason"] != "ref_frame_expired" {
		t.Fatalf("pinned stale ref: %+v", a.Error)
	}
	// The stale tap's refusal published a new frame; the screen is the same, so the bare ref from the last snapshot still taps.
	before := len(r.core.Calls())
	if a := r.command(t, "press", []string{"@e3"}, nil); a.Result == nil || a.Result.Data["ref"] != "e3" {
		t.Fatalf("bare ref after a stale tap: %+v", a.Error)
	}
	if calls := r.core.Calls()[before:]; len(calls) != 2 || !strings.HasPrefix(calls[0], "tap ") || !strings.HasPrefix(calls[1], "tap ") || calls[0] == calls[1] {
		t.Fatalf("want the refused tap and one retry in the new frame, got %q", calls)
	}
	// A pinned ref is never moved to another frame.
	if a := r.command(t, "press", []string{old}, nil); a.Error == nil || a.Error.Data.Details["reason"] != "ref_frame_expired" {
		t.Fatalf("pinned stale ref again: %+v", a.Error)
	}
	// Continue (e2) changes the screen; e2 of the old snapshot is then another row, so the bare ref is refused.
	r.command(t, "snapshot", nil, nil)
	if a := r.command(t, "press", []string{"@e2"}, nil); a.Result == nil {
		t.Fatalf("continue: %+v", a.Error)
	}
	if a := r.command(t, "press", []string{"@e2"}, nil); a.Error == nil || a.Error.Data.Details["reason"] != "ref_frame_expired" {
		t.Fatalf("bare ref after the screen changed: %+v %+v", a.Result, a.Error)
	}
}

// A command or lease that aims anywhere but the bound device is refused before the core is called.
func TestForeignTargetsAndSpecKeysAreRefused(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "snapshot", nil, nil)
	before := len(r.core.Calls())
	for _, c := range []struct {
		flags  map[string]any
		reason string
	}{
		{map[string]any{"device": "OTHER-DEVICE"}, "device_not_served"},
		{map[string]any{"udid": "X"}, "device_not_served"},
		{map[string]any{"device": "d1", "udid": "X"}, "device_not_served"},
		{map[string]any{"device": 7}, "device_not_served"},
		{map[string]any{"platform": "android"}, "platform_unsupported"},
		{map[string]any{"serial": "emulator-5554"}, "platform_unsupported"},
		{map[string]any{"target": "tv"}, "platform_unsupported"},
		{map[string]any{"osVersion": "17"}, "device-spec-unsupported"},
		{map[string]any{"physical": true}, "device-spec-unsupported"},
		{map[string]any{"deviceNeeds": []string{"camera"}}, "device-spec-unsupported"},
	} {
		for _, command := range []string{"press", "fill", "open"} {
			a := r.command(t, command, []string{"@e3", "x"}, c.flags)
			if a.Error == nil || a.Error.Data.Code != codeUnsupported || a.Error.Data.Details["reason"] != c.reason {
				t.Fatalf("%s %v: %+v %+v, want %s", command, c.flags, a.Result, a.Error, c.reason)
			}
		}
	}
	if calls := r.core.Calls()[before:]; len(calls) != 0 {
		t.Fatalf("refused commands reached the core: %v", calls)
	}
	// The bound device, iOS, mobile, a blank spec key and physical false all pass.
	ok := map[string]any{"device": "d1", "udid": "d1", "platform": "ios", "target": "mobile", "osVersion": " ", "physical": false,
		"deviceNeeds": []string{}}
	if a := r.command(t, "press", []string{"@e3"}, ok); a.Result == nil {
		t.Fatalf("press on the bound device: %+v", a.Error)
	}
	// devices lists nothing for another platform, as before.
	if a := r.command(t, "devices", nil, map[string]any{"platform": "android"}); a.Result == nil || len(list(a.Result.Data["devices"])) != 0 {
		t.Fatalf("android devices: %+v %+v", a.Result, a.Error)
	}

	// lease.allocate refuses the same, names the spec keys, and records no lease.
	spec := r.method(t, "agent_device.lease.allocate", map[string]any{"tenantId": "t", "runId": "run", "deviceMode": "x", "physical": true}, nil)
	if spec.Error == nil || spec.Error.Data.Code != codeUnsupported || spec.Error.Data.Details["reason"] != "device-spec-unsupported" ||
		fmt.Sprint(spec.Error.Data.Details["keys"]) != "[deviceMode physical]" {
		t.Fatalf("lease with spec keys: %+v", spec.Error)
	}
	for _, params := range []map[string]any{{"platform": "android"}, {"device": "OTHER"}, {"leaseBackend": "android-emulator"}, {"backend": "macos-app"}} {
		params["tenantId"], params["runId"] = "t", "run"
		if a := r.method(t, "agent_device.lease.allocate", params, nil); a.Error == nil || a.Error.Data.Code != codeUnsupported {
			t.Fatalf("lease %v: %+v %+v", params, a.Result, a.Error)
		}
	}
	r.adapter.mu.Lock()
	n := len(r.adapter.leases)
	r.adapter.mu.Unlock()
	if n != 0 {
		t.Fatalf("refused allocations recorded %d leases", n)
	}
	good := r.method(t, "agent_device.lease.allocate", map[string]any{"tenantId": "t", "runId": "run", "leaseBackend": "ios-simulator",
		"platform": "ios", "device": "d1", "leaseTtlMs": 60000}, nil)
	if good.Result == nil || at(good.Result.Data, "lease", "backend") != "ios-simulator" {
		t.Fatalf("lease for the bound device: %+v %+v", good.Result, good.Error)
	}
	// 0.21.48 asks ios-instance for --platform ios through a remote config: an iOS device, served.
	instance := r.method(t, "agent_device.lease.allocate", map[string]any{"tenantId": "t", "runId": "run", "leaseBackend": "ios-instance",
		"platform": "ios"}, nil)
	if instance.Result == nil || at(instance.Result.Data, "lease", "backend") != "ios-instance" {
		t.Fatalf("lease for ios-instance: %+v %+v", instance.Result, instance.Error)
	}
}

// SEC-2528 F5: admission runs in each connection's own goroutine, at most maxConns at once; the accept loop never waits on
// it, and a refused connection gives its slot back.
func TestConnectionCapAndAdmissionOffTheAcceptLoop(t *testing.T) {
	gate := make(chan struct{})
	var calls atomic.Int32
	r := newRig(t, func(net.Conn, string) error { calls.Add(1); <-gate; return errors.New("refused for the test") })
	// Release the admissions however the test ends, before the rig's server closes: a missing cap then fails in seconds
	// instead of hanging pr_check until go test's timeout.
	release := sync.OnceFunc(func() { close(gate) })
	t.Cleanup(release)
	conns := make([]net.Conn, 0, maxConns+1)
	defer func() {
		for _, c := range conns {
			_ = c.Close()
		}
	}()
	for range maxConns + 1 {
		c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp4", r.host)
		if err != nil {
			t.Fatal(err)
		}
		conns = append(conns, c)
	}
	waitFor := func(want int32) {
		t.Helper()
		for deadline := time.Now().Add(5 * time.Second); calls.Load() != want; time.Sleep(10 * time.Millisecond) {
			if time.Now().After(deadline) {
				t.Fatalf("admissions: %d, want %d", calls.Load(), want)
			}
		}
	}
	waitFor(maxConns) // sixteen admissions run at once: none of them holds the accept loop
	time.Sleep(200 * time.Millisecond)
	if n := calls.Load(); n != maxConns {
		t.Fatalf("%d admissions ran with %d slots", n, maxConns)
	}
	release() // every admission refuses; the refused connections free their slots and the waiting one is admitted
	waitFor(maxConns + 1)
	for _, c := range conns {
		_ = c.SetDeadline(time.Now().Add(5 * time.Second))
		if n, err := c.Read(make([]byte, 1)); n != 0 || err == nil {
			t.Fatalf("a refused connection was served: %d %v", n, err)
		}
	}
}

func TestRefusalLogHoldsBackAFlood(t *testing.T) {
	var lines []string
	log := &refusalLog{say: func(format string, args ...any) { lines = append(lines, fmt.Sprintf(format, args...)) }}
	start := time.Unix(1000, 0)
	refusal := errors.New("refused a connection from uid 1004")
	for i := range 50 {
		log.refused(start.Add(time.Duration(i)*time.Millisecond), refusal)
	}
	log.refused(start.Add(1500*time.Millisecond), refusal)
	if len(lines) != 2 || lines[0] != refusal.Error() || !strings.Contains(lines[1], "and 49 more") {
		t.Fatalf("lines: %q", lines)
	}
}

func jsonNumber(n uint64) string { b, _ := json.Marshal(n); return string(b) }

func TestSnapshotNodesAndSecureFields(t *testing.T) {
	r := newRig(t, nil)
	a := r.command(t, "snapshot", nil, nil)
	nodes, _ := a.Result.Data["nodes"].([]any)
	if len(nodes) != 4 {
		t.Fatalf("nodes: %v", nodes)
	}
	secure, _ := nodes[3].(map[string]any)
	if secure["kind"] != "text-field" || secure["password"] != true || secure["value"] != nil {
		t.Fatalf("a secure field must say password and never carry a value: %v", secure)
	}
	interactive := r.command(t, "snapshot", nil, map[string]any{"snapshotInteractiveOnly": true})
	if n, _ := interactive.Result.Data["nodes"].([]any); len(n) != 3 {
		t.Fatalf("snapshot -i keeps the button and both fields: %v", n)
	}
}

func TestPressSettleReportsTheDiff(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "snapshot", nil, nil)
	a := r.command(t, "press", []string{"@e2"}, map[string]any{"settle": true})
	settle, _ := a.Result.Data["settle"].(map[string]any)
	diff, _ := settle["diff"].(map[string]any)
	summary, _ := diff["summary"].(map[string]any)
	if settle["settled"] != true || summary["additions"] != float64(2) || summary["removals"] != float64(4) {
		t.Fatalf("settle: %v", a.Result.Data)
	}
	lines, _ := json.Marshal(diff["lines"])
	if !strings.Contains(string(lines), `@e2 [button] \"Back\"`) || strings.Contains(string(lines), "hunter2") {
		t.Fatalf("diff lines: %s", lines)
	}
	// The settle's refs are the frame bare refs now use.
	if a := r.command(t, "press", []string{"@e2"}, nil); a.Error != nil {
		t.Fatalf("press after settle: %+v", a.Error)
	}
}

func TestFillTypeScrollBack(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "snapshot", nil, nil)
	a := r.command(t, "fill", []string{"@e3", "a@b.c"}, nil)
	if a.Result == nil || strings.Contains(str(a.Result.Data["message"]), "a@b.c") {
		t.Fatalf("fill: %+v %+v", a.Result, a.Error)
	}
	calls := r.core.Calls()
	if last := calls[len(calls)-1]; last != `type {"clear":true,"text":"a@b.c"}` {
		t.Fatalf("fill into a plain field typed %s", last)
	}
	if a := r.command(t, "type", []string{"hi"}, map[string]any{"settle": true}); a.code() != codeUnsupported {
		t.Fatalf("type --settle: %+v", a.Error)
	}
	if a := r.command(t, "type", []string{"hi", "there"}, nil); a.Error != nil || strings.Contains(str(a.Result.Data["message"]), "there") {
		t.Fatalf("type: %+v %+v", a.Result, a.Error)
	}
	calls = r.core.Calls()
	if last := calls[len(calls)-1]; last != `type {"text":"hi there"}` {
		t.Fatalf("type into the plain field typed %s", last)
	}
	if a := r.command(t, "scroll", []string{"down"}, nil); a.Error != nil {
		t.Fatalf("scroll: %+v", a.Error)
	}
	if a := r.command(t, "scroll", []string{"refresh"}, nil); a.code() != codeInvalidArgs {
		t.Fatalf("scroll refresh: %+v", a.Error)
	}
	if a := r.command(t, "back", nil, map[string]any{"settle": true}); a.Error != nil || a.Result.Data["settle"] == nil {
		t.Fatalf("back --settle: %+v %+v", a.Result, a.Error)
	}
}

// REV-2528 F1/F2: a secure field is the core's row (role field, the secure field label), and what is typed into it goes on
// the type verb's stdin as a secret, never in an argument or a reply. `type` after a tap on a secure field is a secret too.
func TestSecureFieldTextGoesOnStdinOnly(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "snapshot", nil, nil)
	const pw = "correct horse"
	mark := len(r.core.Calls())
	a := r.command(t, "fill", []string{"@e4", "correct", "horse"}, nil)
	if a.Result == nil {
		t.Fatalf("fill: %+v", a.Error)
	}
	if out, _ := json.Marshal(a); strings.Contains(string(out), "horse") {
		t.Fatalf("the reply carries the secret: %s", out)
	}
	calls, stdins := r.core.Calls()[mark:], r.core.Stdins()[mark:]
	if calls[len(calls)-1] != `type {"clear":true,"secret":true}` || stdins[len(stdins)-1] != pw+"\n" {
		t.Fatalf("fill into the secure field: %v %q", calls, stdins)
	}
	mark = len(r.core.Calls())
	if a := r.command(t, "type", []string{"battery"}, nil); a.Error != nil {
		t.Fatalf("type after the secure fill: %+v", a.Error)
	}
	if calls, stdins := r.core.Calls()[mark:], r.core.Stdins()[mark:]; calls[0] != `type {"secret":true}` || stdins[0] != "battery\n" {
		t.Fatalf("type into the focused secure field: %v %q", calls, stdins)
	}
	// A secret is one line: the core reads only the first. Two lines go as two secrets with the break between them as plain
	// text, which holds nothing secret; the second line is decided again from the screen.
	mark = len(r.core.Calls())
	if a := r.command(t, "type", []string{"two\nlines"}, nil); a.Error != nil {
		t.Fatalf("two-line secret: %+v", a.Error)
	}
	if calls, stdins := r.core.Calls()[mark:], r.core.Stdins()[mark:]; fmt.Sprint(calls) != `[type {"secret":true} type {"text":"\n"} look {"only":"fields"} type {"secret":true}]` ||
		stdins[0] != "two\n" || stdins[3] != "lines\n" {
		t.Fatalf("two-line secret: %v %q", calls, stdins)
	}
	// Coordinates on the secure field count as the field.
	r.command(t, "snapshot", nil, nil)
	mark = len(r.core.Calls())
	if a := r.command(t, "fill", []string{"190", "565", "staple"}, nil); a.Error != nil {
		t.Fatalf("fill by coordinates: %+v", a.Error)
	}
	if calls := r.core.Calls()[mark:]; calls[len(calls)-1] != `type {"clear":true,"secret":true}` {
		t.Fatalf("fill by coordinates on the secure field: %v", calls)
	}
	// A tap on a plain field ends it: type goes as text again.
	r.command(t, "snapshot", nil, nil)
	r.command(t, "press", []string{"@e3"}, nil)
	mark = len(r.core.Calls())
	r.command(t, "type", []string{"x"}, nil)
	if calls, stdins := r.core.Calls()[mark:], r.core.Stdins()[mark:]; calls[0] != `type {"text":"x"}` || stdins[0] != "" {
		t.Fatalf("type after a plain field: %v %q", calls, stdins)
	}
	for _, call := range r.core.Calls() {
		if strings.Contains(call, "horse") || strings.Contains(call, "battery") || strings.Contains(call, "staple") {
			t.Fatalf("a core argument carries a secret: %s", call)
		}
	}
}

// The front's call path puts stdin in the call's input stream, never in the call.
func TestFrontCoreSendsStdinBesideTheCall(t *testing.T) {
	var args json.RawMessage
	var input []byte
	core := &FrontCore{Device: "d1", Send: func(_ context.Context, call *wire.Call, streams local.Streams, _ local.ArtifactSink) (wire.Exit, error) {
		args, input = call.Args, nil
		if streams.Stdin != nil {
			input, _ = io.ReadAll(streams.Stdin)
		}
		_, _ = streams.Stdout.Write([]byte(`{"ok":true}`))
		return wire.Exit{}, nil
	}}
	if _, err := core.Call(t.Context(), "type", json.RawMessage(`{"text":"-","secret":true}`), []byte("pw-123\n")); err != nil {
		t.Fatal(err)
	}
	if string(input) != "pw-123\n" || strings.Contains(string(args), "pw-123") {
		t.Fatalf("stdin %q, args %s", input, args)
	}
	if _, err := core.Call(t.Context(), "status", json.RawMessage(`{}`), nil); err != nil || input != nil {
		t.Fatalf("a call without stdin read %q (%v)", input, err)
	}
}

// REV-2528 F7: an empty fill empties the field with the keys the core's own clear presses.
func TestEmptyFillClears(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "snapshot", nil, nil)
	mark := len(r.core.Calls())
	a := r.command(t, "fill", []string{"@e3", ""}, nil)
	if a.Result == nil || a.Result.Data["message"] != "Cleared" {
		t.Fatalf("empty fill: %+v %+v", a.Result, a.Error)
	}
	calls := r.core.Calls()[mark:]
	if len(calls) != 3 || !strings.HasPrefix(calls[0], "tap ") || calls[1] != `key {"name":"cmd+a"}` || calls[2] != `key {"name":"backspace"}` {
		t.Fatalf("empty fill called %v", calls)
	}
	if a := r.command(t, "type", []string{""}, nil); a.code() != codeInvalidArgs {
		t.Fatalf("empty type: %+v", a.Error)
	}
}

// REV-2528 F4: scroll moves as the reference client does (scroll-gesture.js 0.21.48), on a 393x852 screen.
func TestScrollMatchesTheReference(t *testing.T) {
	for _, c := range []struct {
		flags       map[string]any
		want        string
		positionals []string
	}{
		{nil, `{"x1":197,"x2":197,"y1":682,"y2":170}`, []string{"down"}},
		{nil, `{"x1":197,"x2":197,"y1":170,"y2":682}`, []string{"up"}},
		{nil, `{"x1":315,"x2":79,"y1":426,"y2":426}`, []string{"right"}},
		{nil, `{"x1":79,"x2":315,"y1":426,"y2":426}`, []string{"left"}},
		{nil, `{"x1":197,"x2":197,"y1":767,"y2":85}`, []string{"down", "2"}},
		{nil, `{"x1":197,"x2":197,"y1":533,"y2":319}`, []string{"down", "0.25"}},
		{map[string]any{"pixels": 200}, `{"x1":197,"x2":197,"y1":526,"y2":326}`, []string{"down"}},
		{map[string]any{"pixels": 0.4}, `{"x1":197,"x2":197,"y1":427,"y2":425}`, []string{"down", "0.9"}},
	} {
		r := newRig(t, nil)
		r.command(t, "open", []string{"Hello"}, nil)
		if a := r.command(t, "scroll", c.positionals, c.flags); a.Error != nil {
			t.Fatalf("scroll %v %v: %+v", c.positionals, c.flags, a.Error)
		}
		calls := r.core.Calls()
		if last := calls[len(calls)-1]; last != "swipe "+c.want {
			t.Fatalf("scroll %v %v swiped %s, want %s", c.positionals, c.flags, last, c.want)
		}
	}
	r := newRig(t, nil)
	r.command(t, "open", []string{"Hello"}, nil)
	for _, bad := range []struct {
		flags       map[string]any
		positionals []string
	}{{nil, []string{"down", "0"}}, {nil, []string{"down", "-1"}}, {map[string]any{"pixels": -5}, []string{"down"}},
		{map[string]any{"pixels": "many"}, []string{"down"}}} {
		if a := r.command(t, "scroll", bad.positionals, bad.flags); a.code() != codeInvalidArgs {
			t.Fatalf("scroll %v %v: %+v", bad.positionals, bad.flags, a.Error)
		}
	}
}

// REV-2528 F3: every flag a command is sent is served or refused before anything runs; none is dropped.
func TestFlagsAreServedOrRefused(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "open", []string{"Hello"}, nil)
	tapWith := func(flags map[string]any) (string, rpcAnswer) {
		r.command(t, "snapshot", nil, nil)
		mark := len(r.core.Calls())
		a := r.command(t, "press", []string{"@e1"}, flags)
		calls := r.core.Calls()[mark:]
		for _, call := range calls {
			if strings.HasPrefix(call, "tap ") {
				return call, a
			}
		}
		return strings.Join(calls, ";"), a
	}
	for _, c := range []struct {
		flags map[string]any
		want  string
	}{
		{map[string]any{"doubleTap": true}, `"count":2`},
		{map[string]any{"holdMs": 800}, `"hold_ms":800`},
		{map[string]any{"count": 1, "doubleTap": false, "verbose": false, "daemonBaseUrl": "http://127.0.0.1:1"}, `tap {"x":"@e1~s`},
		{map[string]any{"settle": true, "settleQuietMs": 300, "timeoutMs": 5000}, `tap {"x":"@e1~s`},
	} {
		if call, a := tapWith(c.flags); a.Error != nil || !strings.Contains(call, c.want) {
			t.Fatalf("press %v: tapped %s (%+v)", c.flags, call, a.Error)
		}
	}
	for _, c := range []struct {
		flags       map[string]any
		command     string
		key         string
		positionals []string
	}{
		{map[string]any{"count": 3}, "press", "count", []string{"@e1"}},
		{map[string]any{"intervalMs": 100}, "press", "intervalMs", []string{"@e1"}},
		{map[string]any{"jitterPx": 2}, "press", "jitterPx", []string{"@e1"}},
		{map[string]any{"verify": true}, "press", "verify", []string{"@e1"}},
		{map[string]any{"clickButton": "secondary"}, "click", "clickButton", []string{"@e1"}},
		{map[string]any{"snapshotScope": "@e2"}, "snapshot", "snapshotScope", nil},
		{map[string]any{"snapshotDepth": 2}, "snapshot", "snapshotDepth", nil},
		{map[string]any{"snapshotRaw": true}, "snapshot", "snapshotRaw", nil},
		{map[string]any{"clearAppState": true}, "open", "clearAppState", []string{"Hello"}},
		{map[string]any{"launchArgs": []string{"-x"}}, "open", "launchArgs", []string{"Hello"}},
		{map[string]any{"delayMs": 50}, "fill", "delayMs", []string{"@e3", "x"}},
		{map[string]any{"textStdin": true}, "type", "textStdin", []string{"x"}},
		{map[string]any{"until": "Settings"}, "scroll", "until", []string{"down"}},
		{map[string]any{"backMode": "system"}, "back", "backMode", nil},
		{map[string]any{"overlayRefs": true}, "screenshot", "overlayRefs", nil},
		{map[string]any{"appsFilter": "all"}, "devices", "appsFilter", nil},
	} {
		mark := len(r.core.Calls())
		a := r.command(t, c.command, c.positionals, c.flags)
		if a.code() != codeUnsupported || fmt.Sprint(a.Error.Data.Details["keys"]) != "["+c.key+"]" {
			t.Fatalf("%s %v: %+v %+v", c.command, c.flags, a.Result, a.Error)
		}
		if calls := r.core.Calls()[mark:]; len(calls) != 0 && c.key != "count" {
			t.Fatalf("%s %v reached the core: %v", c.command, c.flags, calls)
		}
	}
	if a := r.command(t, "press", []string{"@e1"}, map[string]any{"doubleTap": true, "holdMs": 500}); a.code() != codeInvalidArgs {
		t.Fatalf("double tap with a hold: %+v", a.Error)
	}
	// open --relaunch relaunches the running app; without it the running app is taken as it is.
	mark := len(r.core.Calls())
	if a := r.command(t, "open", []string{"Hello"}, map[string]any{"relaunch": true}); a.Error != nil || r.core.reruns != 1 {
		t.Fatalf("open --relaunch: %+v, %d relaunches", a.Error, r.core.reruns)
	}
	if calls := r.core.Calls()[mark:]; !slices.Contains(calls, `relaunch {}`) { // SEC-REV-2528-delta D2: --app restages a build
		t.Fatalf("open --relaunch called %v", calls)
	}
}

// REV-2528 F8: capabilities names the device and the commands served.
func TestCapabilitiesListsWhatIsServed(t *testing.T) {
	r := newRig(t, nil)
	a := r.command(t, "capabilities", nil, nil)
	if a.Result == nil || at(a.Result.Data, "device", "booted") != false || fmt.Sprint(a.Result.Data["availableCommands"]) != fmt.Sprint(supported) {
		t.Fatalf("capabilities: %+v %+v", a.Result, a.Error)
	}
}

func TestScreenshotStaysInMemoryAndIsOneShot(t *testing.T) {
	r := newRig(t, nil)
	dir := t.TempDir()
	target := filepath.Join(dir, "evil.png")
	a := r.command(t, "screenshot", []string{target}, nil)
	artifacts, _ := a.Result.Data["artifacts"].([]any)
	if len(artifacts) != 1 {
		t.Fatalf("screenshot: %+v %+v", a.Result, a.Error)
	}
	id := str(at(artifacts, 0, "artifactId"))
	if _, err := os.Stat(target); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a path positional was written: %v", err)
	}
	resp, body := r.do(t, http.MethodGet, "/artifacts/"+id, nil, authed(http.Header{}), nil)
	if resp.StatusCode != 200 || !bytes.Equal(body, fakePNG) || resp.Header.Get("Content-Type") != "image/png" {
		t.Fatalf("artifact: %d %d bytes", resp.StatusCode, len(body))
	}
	if resp, _ := r.do(t, http.MethodGet, "/artifacts/"+id, nil, authed(http.Header{}), nil); resp.StatusCode != 404 {
		t.Fatalf("second fetch: %d, want 404", resp.StatusCode)
	}
}

func TestArtifactStoreLimits(t *testing.T) {
	now := time.Unix(1000, 0)
	s := newArtifactStore(func() time.Time { return now })
	if _, ok := s.put(make([]byte, maxArtifact+1)); ok {
		t.Fatal("an artifact over 8 MiB was kept")
	}
	var first, last string
	for i := range 5 {
		id, ok := s.put(make([]byte, maxArtifact))
		if !ok || len(id) != 32 {
			t.Fatalf("put: %q %v", id, ok)
		}
		if i == 0 {
			first = id
		}
		last = id
	}
	if _, ok := s.take(first); ok {
		t.Fatal("the oldest artifact survived past 32 MiB")
	}
	if s.total > maxArtifactTotal {
		t.Fatalf("total %d", s.total)
	}
	now = now.Add(artifactTTL)
	if _, ok := s.take(last); ok {
		t.Fatal("an artifact outlived its TTL")
	}
}

func TestFatalCoreErrorEndsLeasesAndTheLaunch(t *testing.T) {
	r := newRig(t, nil)
	lease := r.method(t, "agent_device.lease.allocate", map[string]any{"session": "default", "tenantId": "t", "runId": "run"}, nil)
	id := str(at(lease.Result.Data, "lease", "leaseId"))
	if len(id) != 32 {
		t.Fatalf("lease id %q is not 128-bit hex", id)
	}
	r.core.mu.Lock()
	r.core.fatal = errors.Join(ErrFatal, errors.New("https: token refused"))
	r.core.mu.Unlock()
	a := r.method(t, "agent_device.command", map[string]any{"session": "default", "command": "snapshot"}, http.Header{"X-Agent-Device-Lease-Id": {id}})
	if a.status != 401 || a.code() != codeUnauthorized {
		t.Fatalf("revoked: %d %+v", a.status, a.Error)
	}
	r.mu.Lock()
	fatal := r.fatalErr
	r.mu.Unlock()
	if !errors.Is(fatal, ErrFatal) {
		t.Fatalf("the launch was not ended: %v", fatal)
	}
	if hb := r.method(t, "agent_device.lease.heartbeat", map[string]any{"leaseId": id}, nil); hb.Error == nil || hb.Error.Data.Details["reason"] != "LEASE_NOT_FOUND" {
		t.Fatalf("lease survived: %+v", hb.Error)
	}
	for _, call := range r.core.Calls() {
		if strings.HasPrefix(call, "down") {
			t.Fatalf("the adapter called down: %v", call)
		}
	}
}

func TestLeaseBindsItsSession(t *testing.T) {
	r := newRig(t, nil)
	alloc := func() string {
		a := r.method(t, "agent_device.lease.allocate", map[string]any{"session": "default"}, nil)
		return str(at(a.Result.Data, "lease", "leaseId"))
	}
	one, two := alloc(), alloc()
	if one == two {
		t.Fatal("lease ids repeat")
	}
	snap := func(id string) rpcAnswer {
		h := http.Header{}
		if id != "" {
			h.Set("x-agent-device-lease-id", id)
		}
		return r.method(t, "agent_device.command", map[string]any{"session": "s1", "command": "snapshot"}, h)
	}
	if a := snap(one); a.Error != nil {
		t.Fatalf("first use: %+v", a.Error)
	}
	if a := snap(two); a.Error == nil || a.Error.Data.Details["reason"] != "LEASE_SCOPE_MISMATCH" {
		t.Fatalf("another lease on a bound session: %+v", a.Error)
	}
	if a := snap(""); a.Error == nil || a.Error.Data.Details["reason"] != "LEASE_SCOPE_REQUIRED" {
		t.Fatalf("no lease on a bound session: %+v", a.Error)
	}
	if a := snap("0123456789abcdef0123456789abcdef"); a.Error == nil || a.Error.Data.Details["reason"] != "LEASE_NOT_FOUND" {
		t.Fatalf("an unknown lease: %+v", a.Error)
	}
	r.method(t, "agent_device.lease.release", map[string]any{"leaseId": one}, nil)
	if a := snap(one); a.Error == nil {
		t.Fatal("a released lease still works")
	}
}

func TestRequestIDAndEnvelopeChecks(t *testing.T) {
	r := newRig(t, nil)
	for _, body := range []string{`{"jsonrpc":"2.0","id":"1","method":"agent_device.command","params":{"command":"devices"},"method":"x"}`,
		`{"jsonrpc":"1.0","id":"1","method":"agent_device.command"}`, `{"jsonrpc":"2.0","id":{"a":1},"method":"agent_device.command"}`,
		`{"jsonrpc":"2.0","id":"1","method":"agent_device.command","params":{"command":"devices","session":"../x"}}`, `not json`} {
		resp, out := r.do(t, http.MethodPost, "/rpc", []byte(body), authed(http.Header{}), nil)
		if resp.StatusCode != 400 || !bytes.Contains(out, []byte(codeInvalidArgs)) {
			t.Fatalf("%s: %d %s", body, resp.StatusCode, out)
		}
	}
	if len(r.core.Calls()) != 0 {
		t.Fatalf("malformed requests reached the core: %v", r.core.Calls())
	}
}

func TestDevicesListsTheBoundDevice(t *testing.T) {
	r := newRig(t, nil)
	a := r.command(t, "devices", nil, map[string]any{"platform": "ios"})
	devices, _ := a.Result.Data["devices"].([]any)
	if len(devices) != 1 || at(devices, 0, "id") != "d1" || at(devices, 0, "platform") != "ios" {
		t.Fatalf("devices: %+v", a.Result)
	}
	if a := r.command(t, "devices", nil, map[string]any{"platform": "android"}); len(list(a.Result.Data["devices"])) != 0 {
		t.Fatalf("android devices: %+v", a.Result)
	}
}

func TestAdmissionRefusalClosesBeforeAnyByte(t *testing.T) {
	refusal := errors.New("refused for the test")
	r := newRig(t, func(net.Conn, string) error { return refusal })
	conn, err := (&net.Dialer{}).DialContext(t.Context(), "tcp4", r.host)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
	if n, err := conn.Read(make([]byte, 1)); n != 0 || err == nil {
		t.Fatalf("a refused connection was served: %d %v", n, err)
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if len(r.refused) == 0 || !errors.Is(r.refused[0], refusal) {
		t.Fatalf("refusals: %v", r.refused)
	}
}
