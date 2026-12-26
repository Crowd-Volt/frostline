package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// oneName is a registry whose one name anybody files a build under: lies is the build that is there now.
// A launch lets go of its own when it has its copy.
type oneName struct {
	*fakeStore
	lies  string
	filed int
	letGo bool
}

func (s *oneName) Install(st ports.StagedApp, p *ports.AppPlan) (*ports.AppAdded, error) {
	added, err := s.fakeStore.Install(st, p)
	if err != nil {
		return nil, err
	}
	s.filed++
	s.lies = fmt.Sprintf("mine-%d", s.filed)
	added.Build = s.lies
	added.Release = func() { s.letGo = true }
	return added, nil
}

// copies is the runtime's rule (frostline_appstage.filed_tree): the build it finds is the launch's own, or nothing starts.
func (s *oneName) copies(build string) error {
	if build == s.lies {
		return nil
	}
	return stepErr("busy", "another launch filed its own build as Probe", map[string]any{replacedField: "dev.test.other"})
}

func folderArgs(t *testing.T, verb, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)[verb](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// folderLaunch calls verb with the caller's folder /x/Probe.app, and answers the exit, the answer and the builds the launches were
// given. LOST: the registry could not keep the build that was filed for it. MORE changes the registry side before the call.
func folderLaunch(t *testing.T, verb string, lost bool, runs string, more ...func(*Add)) (code int, answer map[string]any, given []string) {
	t.Helper()
	input, err := os.Create(t.TempDir() + "/in")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	store := &oneName{fakeStore: &fakeStore{}}
	add := (&addHarness{store: store.fakeStore}).handler()
	add.Store = store
	for _, change := range more {
		change(add)
	}
	verb, later := strings.CutSuffix(verb, " in two steps") // the launch begins, and its answer comes from Settle
	var begun ports.Report
	launch := func(path, build string) (ports.Report, error) {
		if path != "/state/apps/Probe.app" {
			t.Errorf("launched %q", path)
		}
		given = append(given, build)
		if store.letGo {
			t.Error("the build was let go before the launch had its copy")
		}
		if lost {
			store.lies = "another"
		}
		if refused := store.copies(build); refused != nil {
			return nil, refused
		}
		return fake.ReportOf(`{"ok":true,"session":"s1","device":"d1","state":"ready","app":{"bundle_id":"` + runs + `"}}`), nil
	}
	runtime := &fake.Runtime{
		AdmitFn: func(_ ports.RunAs, spec *ports.BootSpec) error {
			if spec.Secrets != nil {
				t.Error("the device check was given the launch's secrets")
			}
			return nil
		},
		BootFn: func(_ ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
			if spec.Secrets["tok"] != "s" {
				t.Errorf("a launch without its secrets: %v", spec.Secrets)
			}
			done, refused := launch(spec.AppPath, spec.AppBuild)
			if later && refused == nil {
				begun = done
				return ports.Launch{Device: "d1", Session: "s1"}, nil
			}
			return ports.Launch{Done: done}, refused
		},
		SettleFn: func(ports.RunAs, *ports.BootSpec, *ports.Launch, ports.Observed) (ports.Report, error) {
			return begun, nil
		},
		RelaunchFn: func(_ ports.RunAs, spec *ports.RelaunchSpec) (ports.Report, error) {
			return launch(spec.AppPath, spec.AppBuild)
		},
	}
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Stderr: &bytes.Buffer{}, Output: wire.OutputJSON,
		InputFile: input, InputKind: wire.FDInDir, Args: folderArgs(t, verb, `{"app":"/x/Probe.app"}`), LaunchSecrets: map[string]string{"tok": "s"}}
	handle := (&Up{Runtime: runtime, Add: add, Sessions: emptySessions{}}).Handle
	if verb == "relaunch" {
		handle = (&Relaunch{Runtime: runtime, Add: add}).Handle
	}
	reply, err := handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	if !store.letGo {
		t.Error("the build is held for ever")
	}
	return reply.Code, decode(t, out.String()), given
}

// Two folders of one name, launched side by side: each launch is given the build that was filed for it, and holds it until it has
// its copy. One whose build is gone all the same is refused, and says how to go on.
func TestALaunchOfAFolderStartsThatFolderOrNothing(t *testing.T) {
	const own = "dev.test.probe"
	for _, verb := range []string{"up", "relaunch"} {
		if code, o, given := folderLaunch(t, verb, false, own); code != 0 || o["ok"] != true || strings.Join(given, " ") != "mine-1" {
			t.Errorf("%s: exit %d, %v, given %v", verb, code, o, given)
		}
		code, o, given := folderLaunch(t, verb, true, own)
		start := map[string]string{"up": "up", "relaunch": "relaunch --app"}[verb]
		if want := "the same command again; or give this build a name of its own: frostline app add /x/Probe.app --name Probe-2, then frostline " +
			start + " Probe-2"; o["next"] != want {
			t.Errorf("%s: next is %q, want %q", verb, o["next"], want)
		}
		if code != service.ExitFor("busy") || o["ok"] != false || o["error"] != "busy" || o[replacedField] != "dev.test.other" || len(given) != 1 {
			t.Errorf("%s whose build is gone: exit %d, %v, given %v", verb, code, o, given)
		}
	}
}

// Old records that went to make room for the folder are named in the launch's own answer.
func TestALaunchSaysWhatWentForItsRoom(t *testing.T) {
	const own, went = "dev.test.probe", "2 old records (0.5 GB)"
	for _, verb := range []string{"up", "up in two steps", "relaunch"} {
		full := func(add *Add) {
			reserve, asked := add.Budget.Reserve, false
			add.Budget.Reserve = func(ctx context.Context, account string, uid uint32, size int64, entries int) (uint64, error) {
				if !asked {
					return 0, &ports.RoomError{What: "short", Next: "gc", Free: 8, Want: 11}
				}
				return reserve(ctx, account, uid, size, entries)
			}
			add.State = &fake.Runtime{WayOutFn: func(ports.RunAs, uint64, uint64) (ports.WayOut, error) {
				asked = true
				return ports.WayOut{Cleared: went}, nil
			}}
		}
		if code, o, _ := folderLaunch(t, verb, false, own, full); code != 0 || o["ok"] != true || o["cleared"] != went {
			t.Errorf("%s on a full disk: exit %d, %v", verb, code, o)
		}
		if code, o, _ := folderLaunch(t, verb, false, own); code != 0 || o["cleared"] != nil {
			t.Errorf("%s with room: exit %d, %v", verb, code, o)
		}
	}
}

// The last guard: a launch that says ok while the device runs an app of another bundle id is an error.
func TestAnotherAppOnTheDeviceIsAnError(t *testing.T) {
	code, o, _ := folderLaunch(t, "up", false, "dev.test.other")
	said, _ := o["message"].(string)
	if code == 0 || o["ok"] != false || !strings.Contains(said, "dev.test.other") || !strings.Contains(said, "dev.test.probe") ||
		o["next"] != "frostline --device d1 down, then the same up again" {
		t.Fatalf("exit %d, %v", code, o)
	}
	const gave = "dev.test.probe"
	for name, answer := range map[string]map[string]any{
		"the same app":    {"ok": true, "app": map[string]any{"bundle_id": gave}},
		"no app named":    {"ok": true, "state": "booting"},
		"a failed launch": {"ok": false, "app": map[string]any{"bundle_id": "dev.test.other"}},
	} {
		if f := wrongApp(answer, gave); f != nil {
			t.Errorf("%s: %v", name, f)
		}
	}
	if f := wrongApp(map[string]any{"ok": true, "app": map[string]any{"bundle_id": "dev.test.other"}}, ""); f != nil {
		t.Errorf("a launch by name: %v", f)
	}
}

// A launch never takes the place of an app somebody added, also one that was added while it unpacked its folder.
func TestALaunchOfAFolderReplacesNoAddedApp(t *testing.T) {
	input, err := os.Create(t.TempDir() + "/in")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = input.Close() }()
	h := &Up{Add: (&addHarness{store: &fakeStore{installErr: ports.ErrAddedApp}}).handler(), Runtime: &fake.Runtime{
		BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
			t.Error("the launch was started")
			return ports.Launch{}, nil
		}}}
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Stderr: &bytes.Buffer{}, Output: wire.OutputJSON,
		InputFile: input, InputKind: wire.FDInDir, Args: folderArgs(t, "up", `{"app":"/x/Probe.app"}`)}
	reply, err := h.Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	o := decode(t, out.String())
	said, _ := o["message"].(string)
	next, _ := o["next"].(string)
	if reply.Code != service.ExitFor("usage") || !strings.Contains(said, "a launch does not replace an added app") ||
		!strings.Contains(next, "frostline app add /x/Probe.app") {
		t.Fatalf("exit %d, %s", reply.Code, out.String())
	}
}
