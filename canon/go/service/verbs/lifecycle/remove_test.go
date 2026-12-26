package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// registry is the registry as `remove` sees it: the apps `apps` lists and who owns each (by listed name). Remove runs the plan the
// handler made as the real store does, under no lock but in its order: pick, busy.
type registry struct {
	removeErr error
	owners    map[string]lifecycle.InstalledApp
	located   map[string]string
	apps      []lifecycle.App
	removed   []string
}

func (r *registry) Locate(path string) (string, bool) { rel, ok := r.located[path]; return rel, ok }

func (r *registry) Remove(plan *ports.AppRemoval) (*ports.AppRemoved, error) {
	rel, ok := plan.Pick()
	if !ok {
		return nil, ports.ErrNoApp
	}
	if _, ok = r.owners[rel]; !ok {
		return nil, ports.ErrNoApp
	}
	path := "/state/apps/" + rel + ".app"
	if plan.Busy != nil {
		if busy := plan.Busy(func(source string) bool { return source == path }); busy != nil {
			return nil, busy
		}
	}
	if r.removeErr != nil {
		return nil, r.removeErr
	}
	r.removed = append(r.removed, rel)
	return &ports.AppRemoved{Path: path}, nil
}

func newRegistry() *registry {
	app := func(stem string) lifecycle.App {
		return lifecycle.App{Name: stem, Display: stem, Path: "/state/apps/" + stem + ".app"}
	}
	return &registry{
		apps:    []lifecycle.App{app("Probe"), app("Notes"), app("Shared")},
		owners:  map[string]lifecycle.InstalledApp{"Probe": {Stem: "Probe"}, "Notes": {Stem: "Notes"}, "Shared": {Stem: "Shared"}},
		located: map[string]string{"/state/apps/Probe.app": "Probe"},
	}
}

func removeHandler(t *testing.T, reg *registry, docs map[string]string) *Remove {
	t.Helper()
	reads := psReads(t, docs)
	reads.AppsDir = "/state/apps"
	reads.Apps = func() ([]lifecycle.App, error) { return reg.apps, nil }
	return &Remove{Reads: reads, Store: reg}
}

func removeArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["app remove"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func runRemove(t *testing.T, h *Remove, p principal.Principal, raw string, mode wire.OutputMode) (service.Reply, string, string) {
	t.Helper()
	var out, errOut bytes.Buffer
	reply, err := h.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: p}, Stdout: &out, Stderr: &errOut, Output: mode, Args: removeArgs(t, raw)})
	if err != nil {
		t.Fatal(err)
	}
	return reply, out.String(), errOut.String()
}

// Once the app is gone its name picks nothing, so the way to erase what it saved is said with its bundle id.
func TestRemoveNamesTheSavedDataByBundleID(t *testing.T) {
	reg := newRegistry()
	reg.apps[0].BundleID = strptr("dev.demo.Probe")
	_, out, _ := runRemove(t, removeHandler(t, reg, nil), member, `{"target":"Probe"}`, wire.OutputJSON)
	if !strings.Contains(out, "(frostline state clear dev.demo.Probe)") {
		t.Fatal(out)
	}
}

func TestRemoveNamesAnAppWithASpaceAsOneWord(t *testing.T) {
	reg := newRegistry()
	reg.apps[0].Name = "My Probe"
	if _, out, _ := runRemove(t, removeHandler(t, reg, nil), member, `{"target":"/state/apps/Probe.app"}`, wire.OutputJSON); !strings.Contains(out, "(frostline state clear 'My Probe')") {
		t.Fatal(out)
	}
}

func TestRemoveTakesTheNamedApp(t *testing.T) {
	for name, c := range map[string]struct {
		target string
		want   string
	}{
		"by name":     {"Probe", "Probe"},
		"with suffix": {"Notes.app", "Notes"},
		"folded":      {"notes", "Notes"},
		"by path":     {"/state/apps/Probe.app", "Probe"},
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			reply, out, _ := runRemove(t, removeHandler(t, reg, nil), member, `{"target":`+quote(c.target)+`}`, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != 0 || o["ok"] != true || o["removed"] != c.want || o["path"] != "/state/apps/"+c.want+".app" || o["cmd"] != "app remove" ||
				o["note"] != "its saved data stays on each device (frostline state clear "+c.want+")" {
				t.Fatalf("exit %d: %v", reply.Code, o)
			}
			if len(reg.removed) != 1 || reg.removed[0] != c.want {
				t.Fatalf("removed %v", reg.removed)
			}
		})
	}
}

func quote(s string) string { b, _ := json.Marshal(s); return string(b) }

// The refusals are the replies a stock 4.38.6 box gave (lab 5, 11-29): their class, exit and words.
func TestRemoveRefusalsAreStocks(t *testing.T) {
	for name, target := range map[string]string{
		"nothing of that name": "Nope",
		"the runtime's own":    "settings",
		"a quote in the name":  "it's",
		"part of a name":       "Prob",
		"a path outside":       "/tmp/Other.app",
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			reply, out, _ := runRemove(t, removeHandler(t, reg, nil), member, `{"target":`+quote(target)+`}`, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != 7 || o["error"] != "not-found" || o["next"] != "frostline app list" || o["ok"] != false || o["cmd"] != "app remove" {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
			if _, has := o["why"]; has {
				t.Fatalf("the object has a why: %v", o)
			}
			if len(reg.removed) != 0 {
				t.Fatalf("a refused remove removed %v", reg.removed)
			}
			if apps, _ := o["apps"].([]any); len(apps) != 3 || apps[0] != "Probe" || apps[2] != "Shared" {
				t.Fatalf("the names it looked among: %v", o["apps"])
			}
		})
	}
}

func session(state, device, source string) string {
	return `{"id":"s1","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"app":{"source":"` + source + `"}}`
}

func TestRemoveIsRefusedWhileALiveSessionRunsTheApp(t *testing.T) {
	for name, c := range map[string]struct {
		docs    map[string]string
		message string
		next    string
	}{
		"a device":     {map[string]string{"d1": session("ready", "d1", "/state/apps/Probe.app")}, "Probe is running on d1; stop it first, once nobody works on it", "frostline --device d1 status"},
		"the solo one": {map[string]string{soloKey: session("launching", "", "/state/apps/Probe.app")}, "Probe is running on the solo session; stop it first, once nobody works on it", "frostline status"},
		"a standby":    {map[string]string{"d2": session("standby", "d2", "/state/apps/Probe.app")}, "Probe is running on d2; stop it first, once nobody works on it", "frostline --device d2 status"},
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			for _, who := range []principal.Principal{member} {
				args := `{"target":"Probe"}`
				reply, out, _ := runRemove(t, removeHandler(t, reg, c.docs), who, args, wire.OutputJSON)
				o := decode(t, out)
				if reply.Code != 4 || o["error"] != "busy" || o["message"] != c.message || o["next"] != c.next || len(reg.removed) != 0 {
					t.Fatalf("%s: exit %d, %v", who.Account, reply.Code, o)
				}
				if reply.Err == nil || reply.Err.Code != wire.CodeBusy {
					t.Fatalf("the wire error is %+v", reply.Err)
				}
			}
		})
	}
}

func TestOnlyALiveSessionOfThatAppBlocksARemove(t *testing.T) {
	for name, docs := range map[string]map[string]string{
		"another app":       {"d1": session("ready", "d1", "/state/apps/Notes.app")},
		"ended":             {"d1": session("ended", "d1", "/state/apps/Probe.app")},
		"failed":            {"d1": session("failed", "d1", "/state/apps/Probe.app")},
		"a dead supervisor": {"d1": strings.Replace(session("ready", "d1", "/state/apps/Probe.app"), `"supervisor_pid":4242`, `"supervisor_pid":9999`, 1)},
		"no app recorded":   {"d1": `{"id":"s1","device":"d1","state":"ready","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`},
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			if reply, out, _ := runRemove(t, removeHandler(t, reg, docs), member, `{"target":"Probe"}`, wire.OutputJSON); reply.Code != 0 || len(reg.removed) != 1 {
				t.Fatalf("exit %d: %s", reply.Code, out)
			}
		})
	}
}

func TestRemoveHumanWordsAreStocks(t *testing.T) {
	_, out, errText := runRemove(t, removeHandler(t, newRegistry(), nil), member, `{"target":"Probe"}`, wire.OutputHuman)
	if out != "✓ remove · removed Probe, path /state/apps/Probe.app, note its saved data stays on each device (frostline state clear Probe)\n" || errText != "" {
		t.Fatalf("success: %q %q", out, errText)
	}
	_, out, errText = runRemove(t, removeHandler(t, newRegistry(), nil), member, `{"target":"Nope"}`, wire.OutputHuman)
	if want := "✗ No added app called 'Nope'.\n  Nothing on screen has that label.\n  Next:  frostline app list\n"; out != "" || errText != want {
		t.Fatalf("not found: %q %q", out, errText)
	}
	docs := map[string]string{"d1": session("ready", "d1", "/state/apps/Probe.app")}
	_, out, errText = runRemove(t, removeHandler(t, newRegistry(), docs), member, `{"target":"Probe"}`, wire.OutputHuman)
	if want := "✗ Probe is running on d1; stop it first, once nobody works on it.\n  Another launch is using this box or device.\n  Next:  frostline --device d1 status\n"; out != "" || errText != want {
		t.Fatalf("busy: %q %q", out, errText)
	}
}

func TestAStoreThatFailsIsAFailureNotARefusal(t *testing.T) {
	reg := newRegistry()
	reg.removeErr = errors.New("rename: permission denied")
	var out bytes.Buffer
	_, err := removeHandler(t, reg, nil).Handle(context.Background(), &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Output: wire.OutputJSON, Args: removeArgs(t, `{"target":"Probe"}`)})
	var wireErr *service.Failure
	if !errors.As(err, &wireErr) || wireErr.Code != wire.CodeDeviceFailure || out.Len() != 0 {
		t.Fatalf("got %v with %q", err, out.String())
	}
}

func TestRemoveIsRegisteredAsAVerbThatConverges(t *testing.T) {
	var found bool
	for _, n := range testFamily().Verbs {
		if n.Name == "app remove" {
			found = n.Repeat == service.Converges
		}
	}
	if !found {
		t.Fatal("remove is not registered as converging")
	}
}
