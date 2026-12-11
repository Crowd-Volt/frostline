package agentdevice

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/service"
)

// replayCore answers with the replies a real core printed on a lab device (testdata/lab), decoding every call as the core
// does. tap takes a ref of the stale reply's frame and answers any other ref with that recorded stale reply.
type replayCore struct {
	t      *testing.T
	look   string // the look reply file
	status string // the status reply file
	calls  []string
	stdins []string
	mu     sync.Mutex
}

func labReply(t *testing.T, name string) []byte {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("testdata", "lab", name)) // #nosec G304 -- the package's own testdata
	if err != nil {
		t.Fatal(err)
	}
	return data
}

// labGen is the frame generation of a recorded reply.
func labGen(t *testing.T, name string) uint64 {
	t.Helper()
	var reply struct {
		Gen uint64 `json:"gen"`
	}
	if err := json.Unmarshal(labReply(t, name), &reply); err != nil || reply.Gen == 0 {
		t.Fatalf("%s: no gen (%v)", name, err)
	}
	return reply.Gen
}

func (c *replayCore) Call(_ context.Context, verb string, args json.RawMessage, stdin []byte) (Reply, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.calls = append(c.calls, verb+" "+string(args))
	c.stdins = append(c.stdins, string(stdin))
	decode := service.SchemaDecoder(fakeCatalog, verb)
	if decode == nil {
		return refusedReply("usage", "the core has no verb "+verb), nil
	}
	if _, err := decode(args); err != nil {
		return refusedReply("usage", "decode: "+err.Error()), nil
	}
	var a map[string]any
	_ = json.Unmarshal(args, &a)
	switch verb {
	case "status":
		return Reply{JSON: labReply(c.t, c.status)}, nil
	case "app list":
		return Reply{JSON: labReply(c.t, "app-list.json")}, nil
	case "look":
		return Reply{JSON: labReply(c.t, c.look)}, nil
	case "tap":
		if ref, _ := a["x"].(string); c.look == "look-onboarding.json" && !strings.HasSuffix(ref, "~s"+jsonNumber(labGen(c.t, "tap-stale.json"))) {
			return Reply{JSON: labReply(c.t, "tap-stale.json"), Code: 1}, nil
		}
		return reply(map[string]any{"ok": true}), nil
	case "type":
		return typedReply(a, stdin), nil
	}
	return refusedReply("usage", "no recorded reply for "+verb), nil
}

func (c *replayCore) Calls() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]string(nil), c.calls...)
}

func replayRig(t *testing.T, core *replayCore) *rig {
	t.Helper()
	r := newRig(t, nil)
	r.adapter.core = core
	return r
}

// The three lab-proof mismatches (c47291a77), against what the core printed: open of the app the device already runs calls
// no up (the core refuses a second one); a snapshot's refs carry the core's 15-digit generation; a bare ref whose tap the
// core refuses as stale is tapped once more in the frame the refusal published, where the same row still is.
func TestLabRepliesOpenSnapshotAndStaleTap(t *testing.T) {
	core := &replayCore{t: t, look: "look-onboarding.json", status: "status-up.json"}
	r := replayRig(t, core)
	if a := r.command(t, "open", []string{"Wikipedia"}, map[string]any{"platform": "ios"}); a.Result == nil ||
		a.Result.Data["appBundleId"] != "org.wikimedia.wikipedia" {
		t.Fatalf("open: %+v %+v", a.Result, a.Error)
	}
	if slices.ContainsFunc(core.Calls(), func(c string) bool { return strings.HasPrefix(c, "up ") }) {
		t.Fatalf("open of the running app called up: %v", core.Calls())
	}
	a := r.command(t, "snapshot", nil, nil)
	gen := labGen(t, "look-onboarding.json")
	if a.Result == nil || jsonNumber(uint64(num(a.Result.Data["refsGeneration"]))) != jsonNumber(gen) || len(list(a.Result.Data["nodes"])) != 10 {
		t.Fatalf("snapshot: %+v %+v", a.Result, a.Error)
	}
	if v := at(a.Result.Data, "viewport", "width"); v != float64(402) {
		t.Fatalf("viewport: %v", a.Result.Data["viewport"])
	}
	mark := len(core.Calls())
	if a := r.command(t, "press", []string{"@e6"}, nil); a.Error != nil {
		t.Fatalf("press @e6 after the core moved its frame: %+v", a.Error)
	}
	want := []string{`tap {"x":"@e6~s` + jsonNumber(gen) + `"}`, `tap {"x":"@e6~s` + jsonNumber(labGen(t, "tap-stale.json")) + `"}`}
	if calls := core.Calls()[mark:]; !slices.Equal(calls, want) {
		t.Fatalf("taps %v, want %v", calls, want)
	}
	// A ref pinned to the old frame is never moved: the client hears the frame expired.
	if a := r.command(t, "press", []string{"@e6~s" + jsonNumber(gen)}, nil); a.Error == nil || a.Error.Data.Details["reason"] != "ref_frame_expired" {
		t.Fatalf("pinned stale ref: %+v %+v", a.Result, a.Error)
	}
}

// REV-2528 F1/F2 against the core's own login form: its secure field is a password node with no value, and a fill sends the
// text only on stdin.
func TestLabRepliesSecureField(t *testing.T) {
	core := &replayCore{t: t, look: "look-login.json", status: "status-up.json"}
	r := replayRig(t, core)
	a := r.command(t, "snapshot", []string{}, map[string]any{"snapshotInteractiveOnly": true})
	var secure, user map[string]any
	for _, n := range list(a.Result.Data["nodes"]) {
		node, _ := n.(map[string]any)
		switch {
		case node["password"] == true:
			secure = node
		case node["kind"] == "text-field":
			user = node
		}
	}
	if secure == nil || secure["type"] != "SecureTextField" || secure["value"] != nil || secure["editable"] != true || user == nil ||
		user["password"] != nil {
		t.Fatalf("fields: secure %v, user %v", secure, user)
	}
	mark := len(core.Calls())
	if a := r.command(t, "fill", []string{"@" + str(secure["ref"]), "hunter2-and-more"}, nil); a.Error != nil {
		t.Fatalf("fill: %+v", a.Error)
	}
	calls := core.Calls()[mark:]
	core.mu.Lock()
	stdin := core.stdins[len(core.stdins)-1]
	core.mu.Unlock()
	if calls[len(calls)-1] != `type {"clear":true,"secret":true}` || stdin != "hunter2-and-more\n" {
		t.Fatalf("fill typed %v, stdin %q", calls, stdin)
	}
}

// REV-2528 F6 against the core's reply for a device that is not up: listed, not booted.
func TestLabRepliesDeviceNotUp(t *testing.T) {
	r := replayRig(t, &replayCore{t: t, look: "look-onboarding.json", status: "status-none.json"})
	a := r.command(t, "devices", nil, nil)
	if a.Result == nil || at(a.Result.Data["devices"], 0, "booted") != false || at(a.Result.Data["devices"], 0, "id") != "d1" {
		t.Fatalf("devices: %+v %+v", a.Result, a.Error)
	}
}
