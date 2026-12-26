package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/capability"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// readyBox is a box with every fact the catalog reads.
func readyBox() capability.Box {
	return capability.Box{capability.FactXCTest: {Known: true, OK: true}, capability.FactShaderTools: {Known: true, OK: true}}
}

// doctor --requires answers the named capabilities in place of the machine check: it asks the runtime nothing, exits 0 when
// none is unsupported and `unsupported` (12) when one is, and says so in JSON and in lines.
func TestDoctorRequiresAnswersEachCapabilityWithoutTheMachineCheck(t *testing.T) {
	t.Parallel()
	rec := &recorder{}
	reads := readsWith(rec)
	reads.Box = readyBox
	h := &Doctor{Reads: reads}

	var out statusOut
	reply, err := h.Handle(t.Context(), memberCall(t, "doctor", `{"requires":"keychain,metal,xctest"}`, "alice", &out, wire.OutputJSON))
	if err != nil || reply.Code != 0 || reply.Err != nil || len(rec.got) != 0 {
		t.Fatalf("all available: %+v %v, runtime asked %d times", reply, err, len(rec.got))
	}
	obj := jsonOut(t, &out)
	caps, _ := obj["capabilities"].([]any)
	if obj["ok"] != true || obj["mode"] != "requires" || obj["cmd"] != "doctor" || len(caps) != 3 {
		t.Fatalf("%v", obj)
	}
	if metal, _ := caps[1].(map[string]any); metal["name"] != "metal" || metal["status"] != "partial" || metal["detail"] == "" {
		t.Fatalf("partial says what is missing: %v", caps[1])
	}

	out.Reset()
	reply, err = h.Handle(t.Context(), memberCall(t, "doctor", `{"requires":"background-tasks,keychain"}`, "alice", &out, wire.OutputJSON))
	if err != nil || reply.Code != service.ExitFor(service.ClassUnsupported) || reply.Err == nil {
		t.Fatalf("unsupported: %+v %v", reply, err)
	}
	if obj := jsonOut(t, &out); obj["ok"] != false || fmt.Sprint(obj["unsupported"]) != "[background-tasks]" || obj["error"] != "unsupported" {
		t.Fatalf("%v", obj)
	}

	out.Reset()
	if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{"requires":"background-tasks"}`, "alice", &out, wire.OutputHuman)); err != nil ||
		!strings.Contains(out.String(), "background-tasks  unsupported: the background task scheduler (dasd) is not hosted") ||
		!strings.Contains(out.String(), "Not available here: background-tasks.") {
		t.Fatalf("%v %q", err, out.String())
	}
}

// A name the catalog lacks is a usage error that lists every name.
func TestDoctorRequiresRefusesAnUnknownNameListingTheKnownOnes(t *testing.T) {
	t.Parallel()
	h := &Doctor{Reads: readsWith(&recorder{})}
	var out statusOut
	reply, err := h.Handle(t.Context(), memberCall(t, "doctor", `{"requires":"push,nfc"}`, "alice", &out, wire.OutputJSON))
	if err != nil || reply.Code != service.ExitFor(service.ClassUsage) {
		t.Fatalf("%+v %v", reply, err)
	}
	obj := jsonOut(t, &out)
	if msg, _ := obj["message"].(string); obj["error"] != "usage" || !strings.Contains(msg, "unknown capability nfc") ||
		!strings.Contains(msg, "background-tasks") {
		t.Fatalf("%v", obj)
	}
}

// A box fact the box lacks makes its capability unsupported, with what the box saw and the fix.
func TestDoctorRequiresReadsTheBoxFacts(t *testing.T) {
	t.Parallel()
	reads := readsWith(&recorder{})
	reads.Box = func() capability.Box {
		return capability.Box{capability.FactXCTest: {Known: true, Saw: "this box has no XCTest files", Fix: "copy them"}}
	}
	var out statusOut
	reply, _ := (&Doctor{Reads: reads}).Handle(t.Context(), memberCall(t, "doctor", `{"requires":"xctest"}`, "", &out, wire.OutputJSON))
	caps, _ := jsonOut(t, &out)["capabilities"].([]any)
	if x, _ := caps[0].(map[string]any); reply.Code != 12 || x["detail"] != "this box has no XCTest files" || x["next"] != nil || x["hint"] != "copy them" {
		t.Fatalf("%+v %v", reply, caps)
	}
}

// bootRecorder fails the test if the launch reaches the runtime.
type bootRecorder struct {
	ports.Booter
	booted bool
}

func (b *bootRecorder) Boot(context.Context, ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
	b.booted = true
	return ports.Launch{}, stepErr("busy", "booted", nil)
}

func requiresUp(t *testing.T, args string, out *strings.Builder) *service.Request {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.NativeDecoders(&cat)["up"](json.RawMessage(args))
	if err != nil {
		t.Fatal(err)
	}
	return &service.Request{Output: wire.OutputJSON, Stdout: out, Stderr: &strings.Builder{}, Args: decoded}
}

// up --requires refuses before anything starts when a named capability is unsupported here, by the kit or by the launch's own
// --variant, naming each with why; an available list lets the launch go on.
func TestUpRequiresRefusesBeforeTheLaunch(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name, args, lacks string
	}{
		{"kit", `{"target":"Demo","requires":"keychain,background-tasks"}`, "background-tasks"},
		{"variant", `{"target":"Demo","requires":"live-activities","variant":"lean+noliveact"}`, "live-activities"},
	} {
		boot := &bootRecorder{}
		h := &Up{Runtime: boot, Reads: Reads{Box: readyBox}}
		var out strings.Builder
		reply, err := h.Handle(t.Context(), requiresUp(t, tc.args, &out))
		if err != nil || reply.Code != service.ExitFor(service.ClassUnsupported) || boot.booted {
			t.Fatalf("%s: %+v %v, booted %v", tc.name, reply, err, boot.booted)
		}
		var obj map[string]any
		if json.Unmarshal([]byte(out.String()), &obj) != nil || obj["error"] != "unsupported" || obj["cmd"] != "up" ||
			!strings.Contains(fmt.Sprint(obj["message"]), tc.lacks) || !strings.Contains(fmt.Sprint(obj["why"]), tc.lacks+": ") ||
			!strings.Contains(fmt.Sprint(obj["next"]), "frostline doctor --requires "+tc.lacks) {
			t.Fatalf("%s: %q", tc.name, out.String())
		}
	}

	boot := &bootRecorder{}
	var out strings.Builder
	if _, err := (&Up{Runtime: boot, Reads: Reads{Box: readyBox}}).Handle(t.Context(), requiresUp(t, `{"target":"Demo","requires":"keychain,xctest"}`, &out)); err != nil || !boot.booted {
		t.Fatalf("an available list launches: %v, booted %v", err, boot.booted)
	}

	boot = &bootRecorder{}
	out.Reset()
	reply, _ := (&Up{Runtime: boot}).Handle(t.Context(), requiresUp(t, `{"target":"Demo","requires":"hologram"}`, &out))
	if reply.Code != service.ExitFor(service.ClassUsage) || boot.booted || !strings.Contains(out.String(), "unknown capability hologram") {
		t.Fatalf("unknown name: %+v %q", reply, out.String())
	}
}

// An up that gives no --variant replays the app's saved recipe variant after the check (frostline_human.up_recipe): its off
// switches count, so a recipe with noliveact refuses `--requires live-activities`; --no-recipe, or a --variant of its own,
// replays nothing and launches.
func TestUpRequiresCountsTheReplayedRecipe(t *testing.T) {
	t.Parallel()
	apps := func() ([]lifecycle.App, error) {
		return []lifecycle.App{
			{Name: "Other", Path: "/apps/Other.app", Launch: json.RawMessage(`{"recipe":{"variant":"nowebkit"}}`)},
			{Name: "Demo", Path: "/apps/Demo.app", Launch: json.RawMessage(`{"recipe":{"variant":"lean+noliveact","minutes":30}}`)},
		}, nil
	}
	for _, tc := range []struct {
		name, args string
		refused    bool
	}{
		{"recipe replayed", `{"target":"Demo","requires":"live-activities"}`, true},
		{"by bundle-free fold", `{"target":"demo","requires":"live-activities"}`, true},
		{"no-recipe", `{"target":"Demo","requires":"live-activities","no_recipe":true}`, false},
		{"own variant", `{"target":"Demo","requires":"live-activities","variant":"lean"}`, false},
		{"another app's recipe", `{"target":"Demo","requires":"webkit"}`, false},
	} {
		boot := &bootRecorder{}
		var out strings.Builder
		reply, err := (&Up{Runtime: boot, Reads: Reads{Box: readyBox, Apps: apps}}).Handle(t.Context(), requiresUp(t, tc.args, &out))
		if err != nil || boot.booted == tc.refused {
			t.Fatalf("%s: %+v %v, booted %v", tc.name, reply, err, boot.booted)
		}
		if tc.refused && (reply.Code != service.ExitFor(service.ClassUnsupported) || !strings.Contains(out.String(), "saved variant") ||
			!strings.Contains(out.String(), "--no-recipe")) {
			t.Fatalf("%s: %q", tc.name, out.String())
		}
	}
}
