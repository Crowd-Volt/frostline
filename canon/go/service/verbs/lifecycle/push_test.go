package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeFiles is the home of one app: it holds what the call staged and what it published.
type fakeFiles struct { //nolint:govet // a test double
	input      ports.PushInput
	entries    []ports.PushEntry
	homes      ports.PushHomes
	targets    []ports.PushTarget
	stageErr   error
	publishErr error
	closed     bool
	published  bool
}

func (f *fakeFiles) Store(key, bundle string) string {
	if bundle == "bad/id" {
		return ""
	}
	return "/state/appdata/" + key + "/" + bundle
}

func (f *fakeFiles) Stage(_ context.Context, in ports.PushInput) (ports.PushStaged, error) {
	f.input = in
	if f.stageErr != nil {
		return nil, f.stageErr
	}
	return f, nil
}
func (f *fakeFiles) Entries() []ports.PushEntry { return f.entries }
func (f *fakeFiles) Close() error               { f.closed = true; return nil }
func (f *fakeFiles) Publish(_ context.Context, homes ports.PushHomes, targets []ports.PushTarget) ([]ports.PushWrote, error) {
	f.homes, f.targets, f.published = homes, targets, true
	if f.publishErr != nil {
		return nil, f.publishErr
	}
	out := make([]ports.PushWrote, len(targets))
	for i, t := range targets {
		out[i] = ports.PushWrote{Files: 1, Bytes: 7, Saved: true, Running: homes.Live != ""}
		if t.Dir {
			out[i].Files = 3
		}
	}
	return out, nil
}

type pushHarness struct { //nolint:govet // a test double
	files    *fakeFiles
	apps     []lifecycle.App
	docs     map[string]string
	owners   map[string]string
	reserved []int64
	depths   []int
	trees    []bool
	released []uint64
	budget   error
}

func (h *pushHarness) handler(t *testing.T) *Push {
	t.Helper()
	reads := psReads(t, h.docs)
	reads.Facts = teamFacts{}
	reads.Apps = func(caller string) ([]lifecycle.App, error) { // the registry lists a caller's own apps and the shared ones
		var out []lifecycle.App
		for i := range h.apps {
			a := h.apps[i]
			if caller == "" && a.Shared || caller != "" && (a.Shared || deref0(a.Owner) == caller) {
				out = append(out, a)
			}
		}
		return out, nil
	}
	owners := map[string]string{"alice": "alice", "alice-2": "alice", "d3": ""}
	for k, v := range h.owners {
		owners[k] = v
	}
	reads.Owners = func(context.Context) (map[string]string, error) { return owners, nil }
	return &Push{Reads: reads, Files: h.files, Budget: PushBudget{
		Reserve: func(_ context.Context, _ string, _ uint32, size int64, depth int, tree bool) (uint64, error) {
			h.reserved, h.depths, h.trees = append(h.reserved, size), append(h.depths, depth), append(h.trees, tree)
			return 7, h.budget
		}, Release: func(hold uint64) { h.released = append(h.released, hold) }}}
}

func pushArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["push-file"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func plistFile(t *testing.T, body string) *os.File {
	t.Helper()
	path := filepath.Join(t.TempDir(), "Info.plist")
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path) //nolint:gosec // a test fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = f.Close() })
	return f
}

const probePlist = `<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>CFBundleIdentifier</key><string>dev.test.probe</string></dict></plist>`

func (h *pushHarness) call(t *testing.T, p principal.Principal, device, raw string, kind wire.FDKind, plist *os.File, mode wire.OutputMode) (service.Reply, string) {
	t.Helper()
	input := plistFile(t, "source")
	var out bytes.Buffer
	c := &service.Request{
		Caller:    service.Caller{Principal: p, Team: true},
		Stdout:    &out,
		Output:    mode,
		Args:      pushArgs(t, raw),
		InputFile: input,
		InputKind: kind,
		InputApp:  plist,
		Device:    wire.DeviceID(device),
	}
	reply, err := h.handler(t).Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	return reply, out.String()
}

func probeApps() []lifecycle.App {
	id := "dev.test.probe"
	return []lifecycle.App{{Name: "alice/Probe", Owner: str1("alice"), BundleID: &id, Path: "/state/apps/alice/Probe.app"},
		{Name: "bob/Probe", Owner: str1("bob"), BundleID: &id, Path: "/state/apps/bob/Probe.app"},
		{Name: "Shared", Shared: true, BundleID: &id, Path: "/state/apps/Shared.app"}}
}

func TestPushIsRegisteredAsALateWriteThatConverges(t *testing.T) {
	var found bool
	for _, n := range Natives(&Reads{}, &fakeStore{}, nil, Budget{}, &Down{}, nil, TestHost{}, nil, PushBudget{}, &service.PageSlot{}, &RuntimeReads{}, &Record{}) {
		if n.Name == "push-file" {
			found = n.Repeat == service.Converges && n.Gate == service.LateWrite
		}
	}
	if !found {
		t.Fatal("push-file is not registered as a late write that converges")
	}
}

func TestAPushAnswersAsStockAnswered(t *testing.T) {
	h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "vault.kdbx"}}}, apps: probeApps()}
	reply, out := h.call(t, member, "alice", `{"app":"Probe","source":"/c/vault.kdbx"}`, wire.FDInFile, nil, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 0 || o["ok"] != true || o["cmd"] != "push-file" || o["app"] != "Probe.app" || o["bundle_id"] != "dev.test.probe" ||
		o["device"] != "@alice" || o["to"] != "documents" || o["running"] != false || o["next"] != "frostline up Probe (it finds the files in its home)" {
		t.Fatalf("exit %d, reply %v", reply.Code, o)
	}
	rows, _ := o["pushed"].([]any)
	row, _ := rows[0].(map[string]any)
	if len(rows) != 1 || row["name"] != "vault.kdbx" || row["path"] != "Documents/vault.kdbx" || row["files"] != 1.0 || row["bytes"] != 7.0 || row["saved"] != true {
		t.Fatalf("rows %v", rows)
	}
	if _, running := row["running"]; running {
		t.Fatalf("a row of a push to nothing running says running: %v", row)
	}
	if h.files.homes.Store != "/state/appdata/@alice/dev.test.probe" || h.files.homes.Live != "" || !h.files.closed {
		t.Fatalf("homes %+v, closed %v", h.files.homes, h.files.closed)
	}
	if h.files.input.Name != "vault.kdbx" || h.files.input.Tree {
		t.Fatalf("input %+v", h.files.input)
	}
	if len(h.released) != 1 || h.released[0] != 7 || h.reserved[0] != 6 || h.depths[0] != 2 || h.trees[0] {
		t.Fatalf("budget: reserved %v depths %v released %v", h.reserved, h.depths, h.released)
	}
	_, human := h.call(t, member, "alice", `{"app":"Probe","source":"/c/vault.kdbx"}`, wire.FDInFile, nil, wire.OutputHuman)
	want := "Pushed 1 item into Probe.app on device @alice\n  Documents/vault.kdbx\n  Next        frostline up Probe (it finds the files in its home)"
	if !strings.Contains(human, want) {
		t.Fatalf("human text %q, want %q", human, want)
	}
}

func TestAPushToARunningAppSaysSoAndNamesNoNextStep(t *testing.T) {
	store := "/state/appdata/@alice/dev.test.probe"
	live := `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"app_data":{"store":"` + store + `"}}`
	h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "a"}, {Name: "d", Dir: true}}}, apps: probeApps(), docs: map[string]string{"alice": live}}
	reply, out := h.call(t, member, "alice", `{"app":"Probe","source":"-","dest":"in/"}`, wire.FDInDir, nil, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 0 || o["running"] != true || o["next"] != nil {
		t.Fatalf("exit %d, reply %v", reply.Code, o)
	}
	if h.files.homes.Live != "/s/dn-aaaaaa/p" || len(h.files.targets) != 2 || h.files.targets[0].Rel != "Documents/in/a" || h.files.targets[1].Rel != "Documents/in/d" || !h.files.targets[1].Dir {
		t.Fatalf("homes %+v targets %+v", h.files.homes, h.files.targets)
	}
	if h.files.input.Name != "" || !h.files.input.Tree {
		t.Fatalf("a tar of several sources is staged with no name: %+v", h.files.input)
	}
	rows, _ := o["pushed"].([]any)
	row, _ := rows[1].(map[string]any)
	if row["running"] != true || row["saved"] != true || row["files"] != 3.0 {
		t.Fatalf("row %v", row)
	}
	// another device's session, an ended one and another app's store are not this app's running copy
	for name, doc := range map[string]string{
		"another device": strings.Replace(live, `"device":"alice"`, `"device":"alice-2"`, 1),
		"ended":          strings.Replace(live, `"state":"ready"`, `"state":"ended"`, 1),
		"another app":    strings.Replace(live, "dev.test.probe", "dev.test.other", 1),
	} {
		key := "alice"
		if name == "another device" {
			key = "alice-2"
		}
		h = &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "a"}}}, apps: probeApps(), docs: map[string]string{key: doc}}
		h.call(t, member, "alice", `{"app":"Probe","source":"/c/a"}`, wire.FDInFile, nil, wire.OutputJSON)
		if h.files.homes.Live != "" {
			t.Errorf("%s: the push went to a running home %q", name, h.files.homes.Live)
		}
	}
}

func TestPushRefusalsAreStocks(t *testing.T) {
	for name, c := range map[string]struct { //nolint:govet // a test table
		who     principal.Principal
		device  string
		args    string
		plist   string
		entries []ports.PushEntry
		exit    int
		class   string
		message string
		next    string
	}{
		"no such app":          {member, "alice", `{"app":"Ghost","source":"/c/f"}`, "", nil, 2, "usage", "no added app 'Ghost'", "frostline apps"},
		"another member's app": {member, "alice", `{"app":"bob/Probe","source":"/c/f"}`, "", nil, 2, "usage", "no added app 'bob/Probe'", "frostline apps"},
		"installed path of nobody's": {member, "alice", `{"app":"/state/apps/bob/Probe.app","source":"/c/f"}`, "", nil, 2, "permission",
			"that path is in the installed-app folder but does not name an app of yours or a shared one", "frostline apps   (your apps and the shared ones, by name)"},
		"no bundle id":     {member, "alice", `{"app":"/c/Foo.app","source":"/c/f"}`, `<plist version="1.0"><dict></dict></plist>`, nil, 2, "usage", "cannot read the bundle id of /c/Foo.app", pushNext},
		"unreadable plist": {member, "alice", `{"app":"/c/Foo.app","source":"/c/f"}`, "not a plist", nil, 2, "usage", "cannot read the bundle id of /c/Foo.app", pushNext},
		"several sources": {member, "alice", `{"app":"Probe","source":"-","dest":"x"}`, "", []ports.PushEntry{{Name: "a"}, {Name: "b"}}, 2, "usage",
			"several sources: DEST must be a folder (end it with /)", pushNext},
		"nothing to push": {member, "alice", `{"app":"Probe","source":"-"}`, "", nil, 2, "usage", "nothing to push (plain files and folders only)", pushNext},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: c.entries}, apps: probeApps()}
			kind := wire.FDInFile
			if strings.Contains(c.args, `"-"`) {
				kind = wire.FDInDir
			}
			var plist *os.File
			if c.plist != "" {
				plist = plistFile(t, c.plist)
			}
			reply, out := h.call(t, c.who, c.device, c.args, kind, plist, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != c.exit || o["error"] != c.class || o["message"] != c.message || o["next"] != c.next || o["ok"] != false || o["cmd"] != "push-file" {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
			if h.files.published || len(h.released) != len(h.reserved) {
				t.Fatalf("a refused push went on or kept its hold: published %v, held %v, released %v", h.files.published, h.reserved, h.released)
			}
		})
	}
}

func TestAPushIsRefusedInTheDeviceChecksWords(t *testing.T) {
	live := `{"id":"s1","device":"d3","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	for name, c := range map[string]struct { //nolint:govet // a test table
		who     principal.Principal
		force   string
		message string
		next    string
	}{
		"a member": {member, "", "device d3 (started before multi-user mode, so it belongs to the admins) is not yours: push-file needs its owner or an admin with --force",
			"frostline push-file   (on your own device, alice; frostline devices shows who owns what)"},
		"an admin": {admin, "", "device d3 (started before multi-user mode, so it belongs to the admins) is not yours: push-file needs its owner (or --force)",
			"frostline push-file --force   (you are an admin: act on it anyway)"},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps(), docs: map[string]string{"d3": live}}
			reply, out := h.call(t, c.who, "d3", `{"app":"Probe","source":"/c/f"}`, wire.FDInFile, nil, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != 2 || o["error"] != "permission" || o["message"] != c.message || o["next"] != c.next || h.files.published || len(h.reserved) != 0 {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
		})
	}
	// the same device with nothing running on it is free to claim, an owned one is authz's to decide, and an admin's --force acts
	for name, c := range map[string]struct {
		docs   map[string]string
		owners map[string]string
		args   string
		who    principal.Principal
	}{
		"nothing runs":  {nil, nil, `{"app":"Shared","source":"/c/f"}`, admin},
		"owned":         {map[string]string{"d3": live}, map[string]string{"d3": "alice"}, `{"app":"Shared","source":"/c/f"}`, member},
		"admin's force": {map[string]string{"d3": live}, nil, `{"app":"Shared","source":"/c/f","force":true}`, admin},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps(), docs: c.docs, owners: c.owners}
			reply, out := h.call(t, c.who, "d3", c.args, wire.FDInFile, nil, wire.OutputJSON)
			if reply.Code != 0 || !h.files.published {
				t.Fatalf("exit %d: %s", reply.Code, out)
			}
		})
	}
}

func TestAPushNamesItsDataKeyAsTheLaunchDoes(t *testing.T) {
	for name, c := range map[string]struct { //nolint:govet // a test table
		who    principal.Principal
		team   bool
		device string
		force  bool
		owners map[string]string
		want   string
	}{
		"the default device":   {member, true, "alice", false, nil, "@alice"},
		"another of the same":  {member, true, "alice-2", false, nil, "@alice@alice-2"},
		"an admin acting":      {admin, true, "alice", true, map[string]string{"alice": "alice"}, "@alice"},
		"an unnamed device":    {principal.Principal{Role: principal.RoleMember, UID: 1000}, false, "", false, nil, "default"},
		"auto":                 {principal.Principal{Role: principal.RoleMember, UID: 1000}, false, "auto", false, nil, "default"},
		"a named device alone": {principal.Principal{Role: principal.RoleMember, UID: 1000}, false, "d2", false, nil, "d2"},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps(), owners: c.owners}
			args := `{"app":"Shared","source":"/c/f"}`
			if c.force {
				args = `{"app":"Shared","source":"/c/f","force":true}`
			}
			input := plistFile(t, "x")
			var out bytes.Buffer
			req := &service.Request{Caller: service.Caller{Principal: c.who, Team: c.team}, Stdout: &out, Output: wire.OutputJSON, Args: pushArgs(t, args), InputFile: input, InputKind: wire.FDInFile, Device: wire.DeviceID(c.device)}
			reply, err := h.handler(t).Handle(t.Context(), req)
			if err != nil || reply.Code != 0 || decode(t, out.String())["device"] != c.want {
				t.Fatalf("exit %d, %v: %s", reply.Code, err, out.String())
			}
		})
	}
}

func TestAPushReadsTheAppsBundleIDFromThePlistTheFrontSent(t *testing.T) {
	h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps()}
	reply, out := h.call(t, member, "alice", `{"app":"/c/Foo.app","source":"/c/f"}`, wire.FDInFile, plistFile(t, probePlist), wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 0 || o["app"] != "Foo.app" || o["bundle_id"] != "dev.test.probe" || o["next"] != "frostline up Foo (it finds the files in its home)" {
		t.Fatalf("exit %d, reply %v", reply.Code, o)
	}
	// an app of the registry named by its folder is the caller's own or a shared one
	h = &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps()}
	reply, out = h.call(t, member, "alice", `{"app":"/state/apps/Shared.app","source":"/c/f"}`, wire.FDInFile, nil, wire.OutputJSON)
	if o = decode(t, out); reply.Code != 0 || o["app"] != "Shared.app" {
		t.Fatalf("exit %d, reply %v", reply.Code, o)
	}
}

func TestAPushThatCannotBeStagedOrPublishedFreesItsRoom(t *testing.T) {
	for name, c := range map[string]struct { //nolint:govet // a test table
		stage, publish error
		budget         error
		code           int
		class, message string
	}{
		"the input is refused":  {&ports.AppError{Class: "stage", What: "could not stage app: invalid app input archive"}, nil, nil, 125, "stage", "could not stage app: invalid app input archive"},
		"the destination fails": {nil, &ports.AppError{Class: "usage", What: "cannot write push-file destination: Not a directory"}, nil, 2, "usage", "cannot write push-file destination: Not a directory"},
		"no room":               {nil, nil, errors.New("no room"), 125, "stage", "could not stage push-file: invalid input"},
		"the budget says what holds the room": {nil, nil, &ports.RoomError{What: "your saved app data alone takes your share", Next: "frostline data clear com.example.big --device t3"},
			125, "stage", "could not stage push-file: no room: your saved app data alone takes your share"},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}, stageErr: c.stage, publishErr: c.publish}, apps: probeApps(), budget: c.budget}
			reply, out := h.call(t, member, "alice", `{"app":"Probe","source":"/c/f"}`, wire.FDInFile, nil, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != c.code || o["error"] != c.class || o["message"] != c.message {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
			if c.budget == nil && (len(h.released) != 1 || h.released[0] != 7) {
				t.Fatalf("the hold of the room was not released once: %v", h.released)
			}
		})
	}
}

func TestAPushOfMoreThanTheLimitIsRefusedBeforeAnythingIsHeld(t *testing.T) {
	h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps()}
	path := filepath.Join(t.TempDir(), "big")
	f, err := os.Create(path) //nolint:gosec // a test fixture
	if err != nil {
		t.Fatal(err)
	}
	if err = f.Truncate(pushMaxBytes + 1); err != nil {
		t.Fatal(err)
	}
	_ = f.Close()
	input, err := os.Open(path) //nolint:gosec // a test fixture
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	var out bytes.Buffer
	reply, err := h.handler(t).Handle(t.Context(), &service.Request{
		Caller:    service.Caller{Principal: member, Team: true},
		Stdout:    &out,
		Output:    wire.OutputJSON,
		Args:      pushArgs(t, `{"app":"Probe","source":"/c/f"}`),
		InputFile: input,
		InputKind: wire.FDInFile,
		Device:    "alice",
	})
	o := decode(t, out.String())
	if err != nil || reply.Code != 2 || o["message"] != "push-file takes at most 64 MiB at a time" || len(h.reserved) != 0 {
		t.Fatalf("exit %d, %v: %v, held %v", reply.Code, err, o, h.reserved)
	}
}

func TestPushDestinationRules(t *testing.T) {
	for name, c := range map[string]struct { //nolint:govet // a test table
		names []string
		dest  string
		to    string
		want  []string
		err   string
	}{
		"documents by default": {[]string{"a.txt"}, "", "documents", []string{"Documents/a.txt"}, ""},
		"a named file":         {[]string{"a.txt"}, "b/c.txt", "documents", []string{"Documents/b/c.txt"}, ""},
		"a folder dest":        {[]string{"a.txt"}, "b/", "documents", []string{"Documents/b/a.txt"}, ""},
		"several into one":     {[]string{"a", "b"}, "d/", "documents", []string{"Documents/d/a", "Documents/d/b"}, ""},
		"on my iphone":         {[]string{"a"}, "", "files", []string{"Library/Group Containers/group.com.apple.FileProvider.LocalStorage/File Provider Storage/a"}, ""},
		"home":                 {[]string{"a"}, "Library/Application Support/x", "home", []string{"Library/Application Support/x"}, ""},
		"home without dest":    {[]string{"a"}, "", "home", nil, "--to home needs DEST (a path relative to the app's home)"},
		"dotdot":               {[]string{"a"}, "../x", "home", nil, "DEST must be a relative path inside the app's home without \"..\": ../x"},
		"absolute":             {[]string{"a"}, "/x", "home", nil, "DEST must be a relative path inside the app's home without \"..\": /x"},
		"our own folder":       {[]string{"a"}, ".frostline-x", "home", nil, "DEST must be a relative path inside the app's home without \"..\": .frostline-x"},
		"too deep":             {[]string{"a"}, strings.Repeat("d/", 32) + "f", "files", nil, "DEST must be a relative path"},
		"unknown place":        {[]string{"a"}, "", "cloud", nil, "--to takes documents, files or home, not \"cloud\""},
	} {
		t.Run(name, func(t *testing.T) {
			got, err := lifecycle.PushDestination(c.names, c.dest, c.to)
			if c.err != "" {
				if err == nil || !strings.HasPrefix(err.Error(), c.err) {
					t.Fatalf("got %v, %v, want %q", got, err, c.err)
				}
				return
			}
			if err != nil || strings.Join(got, "|") != strings.Join(c.want, "|") {
				t.Fatalf("got %v, %v, want %v", got, err, c.want)
			}
		})
	}
}

func TestAStorageFailureNeverNamesThePrivatePathItFailedOn(t *testing.T) {
	for name, c := range map[string]struct{ stage, publish error }{
		"staging":    {&os.PathError{Op: "open", Path: "/private/core-io/push-abc/input", Err: os.ErrPermission}, nil},
		"publishing": {nil, &os.PathError{Op: "open", Path: "/private/appdata/@alice/x/home", Err: os.ErrPermission}},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}, stageErr: c.stage, publishErr: c.publish}, apps: probeApps()}
			input := plistFile(t, "x")
			var out bytes.Buffer
			_, err := h.handler(t).Handle(t.Context(), &service.Request{
				Caller:    service.Caller{Principal: member, Team: true},
				Stdout:    &out,
				Output:    wire.OutputJSON,
				Args:      pushArgs(t, `{"app":"Probe","source":"/c/f"}`),
				InputFile: input,
				InputKind: wire.FDInFile,
				Device:    "alice",
			})
			var failed *service.Failure
			if !errors.As(err, &failed) || strings.Contains(failed.Message, "/private") || out.Len() != 0 || len(h.released) != 1 {
				t.Fatalf("err %v, out %q, released %v", err, out.String(), h.released)
			}
		})
	}
}

// A Code Mode run reaches only a device its member owns (frostline_core.run_owner_refusal): the live session's own owner, else the
// device's registered one, and an admin's --force does not widen it.
func TestACodeModePushReachesOnlyADeviceItsMemberOwns(t *testing.T) {
	live := func(device string) string {
		return `{"id":"s1","device":"` + device + `","run":"/state/runs/r1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	for name, c := range map[string]struct {
		docs     map[string]string
		owners   map[string]string
		runOwner string
		args     string
		device   string
		who      principal.Principal
		denied   bool
	}{
		"own registered device, nothing running": {who: member, device: "alice", args: `{"app":"Shared","source":"/c/f"}`},
		"another member's device":                {who: member, device: "bob", owners: map[string]string{"bob": "bob"}, args: `{"app":"Shared","source":"/c/f"}`, denied: true},
		"an admin's force changes nothing":       {who: admin, device: "bob", owners: map[string]string{"bob": "bob"}, args: `{"app":"Shared","source":"/c/f","force":true}`, denied: true},
		"no device named":                        {who: member, device: "", args: `{"app":"Shared","source":"/c/f"}`, denied: true},
		"a free device nothing runs on":          {who: member, device: "d3", args: `{"app":"Shared","source":"/c/f"}`},
		"a live session of the member's run":     {who: member, device: "alice", docs: map[string]string{"alice": live("alice")}, runOwner: "alice", args: `{"app":"Shared","source":"/c/f"}`},
		"a live session of someone else's run":   {who: member, device: "alice", docs: map[string]string{"alice": live("alice")}, runOwner: "carol", args: `{"app":"Shared","source":"/c/f"}`, denied: true},
		"an unowned device a session runs on":    {who: admin, device: "d3", docs: map[string]string{"d3": live("d3")}, args: `{"app":"Shared","source":"/c/f","force":true}`, denied: true},
	} {
		t.Run(name, func(t *testing.T) {
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}}, apps: probeApps(), docs: c.docs, owners: c.owners}
			handler := h.handler(t)
			handler.RunOwners = func(context.Context) (map[string]string, error) {
				if c.runOwner == "" {
					return map[string]string{}, nil
				}
				return map[string]string{"r1": c.runOwner}, nil
			}
			var out bytes.Buffer
			req := &service.Request{
				Caller:    service.Caller{Principal: c.who, Team: true, RunOwnerOnly: true},
				Stdout:    &out,
				Output:    wire.OutputJSON,
				Args:      pushArgs(t, c.args),
				InputFile: plistFile(t, "x"),
				InputKind: wire.FDInFile,
				Device:    wire.DeviceID(c.device),
			}
			if _, err := handler.Handle(t.Context(), req); err != nil {
				t.Fatal(err)
			}
			if c.denied && (h.files.published || h.files.input.Copy != nil) {
				t.Fatalf("a refused push staged or published: %+v", h.files)
			}
			if !c.denied && !h.files.published {
				t.Fatalf("the push did not run: %s", out.String())
			}
			if c.denied && !strings.Contains(out.String(), "a code-mode run reaches only a device its member owns") {
				t.Fatalf("answer %q", out.String())
			}
		})
	}
}
