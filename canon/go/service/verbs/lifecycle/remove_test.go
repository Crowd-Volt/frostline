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
// handler made as the real store does, under no lock but in its order: pick, ownership, busy.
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
	app, ok := r.owners[rel]
	if !ok {
		return nil, ports.ErrNoApp
	}
	if plan.Check != nil {
		if refused := plan.Check(app); refused != nil {
			return nil, &ports.AppError{Class: "permission", What: refused.Message, Next: refused.Next}
		}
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
	one := func(owner, stem string) lifecycle.InstalledApp {
		return lifecycle.InstalledApp{Owner: owner, Stem: stem, Namespaced: owner != ""}
	}
	own := func(owner, stem string) lifecycle.App {
		return lifecycle.App{Name: owner + "/" + stem, Owner: &owner, Display: stem, Path: "/state/apps/" + owner + "/" + stem + ".app"}
	}
	carol, legacy := "carol", "Legacy"
	return &registry{
		apps: []lifecycle.App{own("alice", "Probe"), own("alice", "Notes"), own("bob", "Probe"),
			{Name: "Shared", Owner: &carol, Shared: true, Display: "Shared", Path: "/state/apps/Shared.app"},
			{Name: legacy, Shared: true, Display: legacy, Path: "/state/apps/Legacy.app"}},
		owners: map[string]lifecycle.InstalledApp{"alice/Probe": one("alice", "Probe"), "alice/Notes": one("alice", "Notes"), "bob/Probe": one("bob", "Probe"),
			"Shared": {Owner: "carol", Stem: "Shared"}, "Legacy": {Stem: "Legacy"}},
		located: map[string]string{"/state/apps/alice/Probe.app": "alice/Probe"},
	}
}

func removeHandler(t *testing.T, reg *registry, docs map[string]string) *Remove {
	t.Helper()
	reads := psReads(t, docs)
	reads.Facts = teamFacts{}
	reads.AppsDir = "/state/apps"
	reads.Apps = func(string) ([]lifecycle.App, error) { return reg.apps, nil }
	return &Remove{Reads: reads, Store: reg}
}

func removeArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["remove"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func runRemove(t *testing.T, h *Remove, p principal.Principal, raw string, mode wire.OutputMode) (service.Reply, string, string) {
	t.Helper()
	var out, errOut bytes.Buffer
	reply, err := h.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: p, Team: true}, Stdout: &out, Stderr: &errOut, Output: mode, Args: removeArgs(t, raw)})
	if err != nil {
		t.Fatal(err)
	}
	return reply, out.String(), errOut.String()
}

func TestRemoveTakesTheCallersOwnApp(t *testing.T) {
	for name, c := range map[string]struct {
		target string
		want   string
		who    principal.Principal
	}{
		"member by short name": {"Probe", "alice/Probe", member},
		"member qualified":     {"alice/Probe", "alice/Probe", member},
		"member with suffix":   {"Notes.app", "alice/Notes", member},
		"member folded":        {"notes", "alice/Notes", member},
		"admin its shared app": {"Shared", "Shared", admin},
		"admin by path":        {"/state/apps/alice/Probe.app", "", admin}, // refused: alice's, no --force (below)
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			reply, out, _ := runRemove(t, removeHandler(t, reg, nil), c.who, `{"target":`+quote(c.target)+`}`, wire.OutputJSON)
			if c.want == "" {
				if reply.Code != 2 {
					t.Fatalf("exit %d: %s", reply.Code, out)
				}
				return
			}
			o := decode(t, out)
			if reply.Code != 0 || o["ok"] != true || o["removed"] != c.want || o["path"] != "/state/apps/"+c.want+".app" || o["cmd"] != "remove" ||
				o["note"] != "its saved data stays on each device (frostline data clear "+c.want+")" {
				t.Fatalf("exit %d: %v", reply.Code, o)
			}
			if len(reg.removed) != 1 || reg.removed[0] != c.want {
				t.Fatalf("removed %v", reg.removed)
			}
		})
	}
}

func quote(s string) string { b, _ := json.Marshal(s); return string(b) }

type refusalCase struct {
	args    string
	class   string
	message string
	next    string
	who     principal.Principal
	exit    int
}

const (
	notYoursNext = "frostline apps   (yours are listed as alice/NAME)"
	needsOwner   = ": remove needs its owner or an admin with --force"
)

// The refusals are the replies a stock 4.38.6 box gave (lab 5, 11-29): their class, exit and words.
func TestRemoveRefusalsAreStocks(t *testing.T) {
	notFound := func(who principal.Principal, target, shown string) refusalCase {
		return refusalCase{who: who, args: `{"target":` + quote(target) + `}`, exit: 7, class: "not-found", message: "no added app called " + shown, next: "frostline apps"}
	}
	for name, c := range map[string]refusalCase{
		"another member's": {who: member, args: `{"target":"bob/Probe"}`, exit: 2, class: "permission", next: notYoursNext,
			message: "bob/Probe is not yours (it belongs to bob)" + needsOwner},
		"a shared app": {who: member, args: `{"target":"Shared"}`, exit: 2, class: "permission", next: notYoursNext,
			message: "Shared is not yours (it belongs to carol)" + needsOwner},
		"a legacy shared app": {who: member, args: `{"target":"Legacy"}`, exit: 2, class: "permission", next: notYoursNext,
			message: "Legacy is not yours (a shared app added before multi-user mode belongs to the admins)" + needsOwner},
		"a member's, by an admin": {who: admin, args: `{"target":"alice/Probe"}`, exit: 2, class: "permission",
			next:    "frostline remove alice/Probe --force   (you are an admin)",
			message: "alice/Probe is not yours (it belongs to alice): remove needs its owner (or --force)"},
		"a force that is not an admin's": {who: member, args: `{"target":"bob/Probe","force":true}`, exit: 2, class: "permission", next: notYoursNext,
			message: "bob/Probe is not yours (it belongs to bob)" + needsOwner},
		"nothing of that name": notFound(member, "Nope", "'Nope'"),
		"the runtime's own":    notFound(member, "settings", "'settings'"),
		"a quote in the name":  notFound(admin, "it's", `"it's"`),
		"part of a name":       notFound(member, "Prob", "'Prob'"),
		"another's bare name":  notFound(admin, "Notes", "'Notes'"),
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			reply, out, _ := runRemove(t, removeHandler(t, reg, nil), c.who, c.args, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != c.exit || o["error"] != c.class || o["message"] != c.message || o["next"] != c.next || o["ok"] != false || o["cmd"] != "remove" {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
			if _, has := o["why"]; has {
				t.Fatalf("the object has a why: %v", o)
			}
			if len(reg.removed) != 0 {
				t.Fatalf("a refused remove removed %v", reg.removed)
			}
			if c.class == "not-found" {
				apps, _ := o["apps"].([]any)
				if len(apps) != 5 || apps[0] != "alice/Probe" || apps[4] != "Legacy" {
					t.Fatalf("the names it looked among: %v", o["apps"])
				}
			}
		})
	}
}

func TestAnAdminMayRemoveAMembersAppWithForce(t *testing.T) {
	reg := newRegistry()
	reply, out, _ := runRemove(t, removeHandler(t, reg, nil), admin, `{"target":"alice/Probe","force":true}`, wire.OutputJSON)
	if reply.Code != 0 || decode(t, out)["removed"] != "alice/Probe" {
		t.Fatalf("exit %d: %s", reply.Code, out)
	}
	reg = newRegistry()
	if reply, out, _ = runRemove(t, removeHandler(t, reg, nil), admin, `{"target":"Legacy","force":true}`, wire.OutputJSON); reply.Code != 0 || decode(t, out)["removed"] != "Legacy" {
		t.Fatalf("a legacy shared app, forced: exit %d: %s", reply.Code, out)
	}
	if reply, out, _ = runRemove(t, removeHandler(t, newRegistry(), nil), admin, `{"target":"Legacy"}`, wire.OutputJSON); reply.Code != 2 ||
		decode(t, out)["message"] != "Legacy is not yours (a shared app added before multi-user mode belongs to the admins): remove needs its owner (or --force)" {
		t.Fatalf("a legacy shared app, not forced: exit %d: %s", reply.Code, out)
	}
}

// An absolute path of a registry folder names the app for any caller but a member (a member's names are the registry's).
func TestAnAbsolutePathNamesTheAppExceptForAMember(t *testing.T) {
	reg := newRegistry()
	reply, out, _ := runRemove(t, removeHandler(t, reg, nil), admin, `{"target":"/state/apps/alice/Probe.app","force":true}`, wire.OutputJSON)
	if reply.Code != 0 || decode(t, out)["removed"] != "alice/Probe" {
		t.Fatalf("exit %d: %s", reply.Code, out)
	}
	if reply, out, _ = runRemove(t, removeHandler(t, newRegistry(), nil), member, `{"target":"/state/apps/alice/Probe.app"}`, wire.OutputJSON); reply.Code != 7 {
		t.Fatalf("a member's path is no name: exit %d: %s", reply.Code, out)
	}
	if reply, out, _ = runRemove(t, removeHandler(t, newRegistry(), nil), admin, `{"target":"/tmp/Other.app","force":true}`, wire.OutputJSON); reply.Code != 7 {
		t.Fatalf("a path outside the registry: exit %d: %s", reply.Code, out)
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
		"a device":     {map[string]string{"d1": session("ready", "d1", "/state/apps/alice/Probe.app")}, "Probe is running on d1; stop it first", "frostline down --device d1"},
		"the solo one": {map[string]string{soloKey: session("launching", "", "/state/apps/alice/Probe.app")}, "Probe is running on the solo session; stop it first", "frostline down"},
		"a standby":    {map[string]string{"d2": session("standby", "d2", "/state/apps/alice/Probe.app")}, "Probe is running on d2; stop it first", "frostline down --device d2"},
	} {
		t.Run(name, func(t *testing.T) {
			reg := newRegistry()
			for _, who := range []principal.Principal{member, admin} {
				args := `{"target":"alice/Probe","force":true}`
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
		"another app":       {"d1": session("ready", "d1", "/state/apps/alice/Notes.app")},
		"ended":             {"d1": session("ended", "d1", "/state/apps/alice/Probe.app")},
		"failed":            {"d1": session("failed", "d1", "/state/apps/alice/Probe.app")},
		"a dead supervisor": {"d1": strings.Replace(session("ready", "d1", "/state/apps/alice/Probe.app"), `"supervisor_pid":4242`, `"supervisor_pid":9999`, 1)},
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
	if out != "✓ remove · removed alice/Probe, path /state/apps/alice/Probe.app, note its saved data stays on each device (frostline data clear alice/Probe)\n" || errText != "" {
		t.Fatalf("success: %q %q", out, errText)
	}
	_, out, errText = runRemove(t, removeHandler(t, newRegistry(), nil), member, `{"target":"Nope"}`, wire.OutputHuman)
	if want := "✗ No added app called 'Nope'.\n  Nothing on screen has that label.\n  Next:  frostline apps\n"; out != "" || errText != want {
		t.Fatalf("not found: %q %q", out, errText)
	}
	docs := map[string]string{"d1": session("ready", "d1", "/state/apps/alice/Probe.app")}
	_, out, errText = runRemove(t, removeHandler(t, newRegistry(), docs), member, `{"target":"Probe"}`, wire.OutputHuman)
	if want := "✗ Probe is running on d1; stop it first.\n  Another launch is using this box or device.\n  Next:  frostline down --device d1\n"; out != "" || errText != want {
		t.Fatalf("busy: %q %q", out, errText)
	}
}

func TestAStoreThatFailsIsAFailureNotARefusal(t *testing.T) {
	reg := newRegistry()
	reg.removeErr = errors.New("rename: permission denied")
	var out bytes.Buffer
	_, err := removeHandler(t, reg, nil).Handle(context.Background(), &service.Request{Caller: service.Caller{Principal: member, Team: true}, Stdout: &out, Output: wire.OutputJSON, Args: removeArgs(t, `{"target":"Probe"}`)})
	var wireErr *service.Failure
	if !errors.As(err, &wireErr) || wireErr.Code != wire.CodeDeviceFailure || out.Len() != 0 {
		t.Fatalf("got %v with %q", err, out.String())
	}
}

func TestRemoveIsRegisteredAsAGrantedVerbThatConverges(t *testing.T) {
	var found bool
	for _, n := range Natives(&Reads{}, &fakeStore{}, nil, Budget{}, &Down{}, nil, TestHost{}, nil, PushBudget{}, &service.PageSlot{}, &RuntimeReads{}, &Record{}) {
		if n.Name == "remove" {
			found = n.Repeat == service.Converges && n.Gate == service.GrantRequired
		}
	}
	if !found {
		t.Fatal("remove is not registered as granted and converging")
	}
}
