package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"maps"
	"net"
	"os"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/service"
	"frostline/service/calllog"
)

// productionNatives is the registry the core builds, over a fresh store.
func productionNatives(t *testing.T) *service.Natives {
	t.Helper()
	state := t.TempDir()
	store := testOwners(t)
	bridge := &legacyBridge{owners: store}
	bridge.archives.sessions = store
	cat := catalog()
	families, closeNatives, err := coreFamilies(t.Context(), bridge, store, cat, hostfacts.Host{State: state, Owners: store},
		func(string) (uint32, error) { return 0, errors.New("not a member") }, nil, newBlobStore(state, &bridge.archives),
		t.TempDir(), state, 0, "owner")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = closeNatives() })
	registry, err := service.NewFamilies(families...)
	if err != nil {
		t.Fatal(err)
	}
	return registry
}

// The registry the core builds is exactly the verbs the manifest calls Go: a verb flipped to Go with no registration fails
// here, not a user, and a registration for a verb the manifest does not call Go is dead code.
func TestTheRegistryIsTheManifestsGoVerbs(t *testing.T) {
	t.Parallel()
	var want []string
	for name, row := range catalog().Verbs {
		if row.Impl == string(service.ImplGo) {
			want = append(want, name)
		}
	}
	slices.Sort(want)
	if got := productionNatives(t).Names(); !slices.Equal(got, want) {
		t.Fatalf("registered %v, the manifest's Go verbs %v", got, want)
	}
}

// A verb's OnLiveDevice is frostline_core.ACTS_ON_LIVE_DEVICE: a verb that flips to Go and is in the Python set is scoped.
func TestScopedVerbsAreThoseOnPythonsLiveDeviceList(t *testing.T) {
	t.Parallel()
	source, err := os.ReadFile("../../../stack/tools/frostline_core.py")
	if err != nil {
		t.Fatal(err)
	}
	listed := regexp.MustCompile(`(?s)ACTS_ON_LIVE_DEVICE = frozenset\(\((.*?)\)\)`).FindSubmatch(source)
	if listed == nil {
		t.Fatal("ACTS_ON_LIVE_DEVICE not found")
	}
	python := map[string]bool{}
	for _, name := range regexp.MustCompile(`'([a-z-]+)'`).FindAllStringSubmatch(string(listed[1]), -1) {
		python[name[1]] = true
	}
	registry := productionNatives(t)
	checked := 0
	for _, native := range registry.Verbs() {
		// The observation waits gate their reads themselves, and are in Python's set for a reason that is not the live device.
		if slices.Contains([]string{"expect", "find", "wait-for", "wait-stable"}, native.Name) {
			continue
		}
		checked++
		if live := native.OnLiveDevice || native.LiveWhen != nil; live != python[native.Name] { // snapshot is live for its thread snapshot only
			t.Errorf("%s: OnLiveDevice %v, Python's ACTS_ON_LIVE_DEVICE %v", native.Name, live, python[native.Name])
		}
	}
	for name := range python {
		if _, registered := registry.Lookup(name); !registered && catalog().Verbs[name].Impl == string(service.ImplGo) {
			t.Errorf("%s is served by Go and acts on a live device, and is not registered", name)
		}
	}
	if checked < 10 {
		t.Fatalf("only %d verbs checked", checked)
	}
}

// walkRuns keeps the lines the call log writes.
type walkRuns struct {
	lines []string
	mu    sync.Mutex
}

func (r *walkRuns) RecordCall(_ context.Context, _ model.DeviceID, line func(model.TimeScale) []byte) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.lines = append(r.lines, string(line(1)))
	return nil
}

func (r *walkRuns) rows() []string {
	r.mu.Lock()
	defer r.mu.Unlock()
	return slices.Clone(r.lines)
}

// lockedBuffer is a log destination the server and the test both touch.
type lockedBuffer struct {
	b  bytes.Buffer
	mu sync.Mutex
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) lines() []string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return strings.Split(strings.TrimSpace(l.b.String()), "\n")
}

// walkBox serves natives on the real manifest and a socket, as the service account on a box with no team. The call log goes to runs and the core's log to logs.
func walkBox(t *testing.T, natives *service.Natives) (sock string, runs *walkRuns, logs *lockedBuffer) {
	t.Helper()
	uid, _, _ := me(t)
	cat := catalog()
	verbs, err := service.ManifestFromSchema(cat)
	if err != nil {
		t.Fatal(err)
	}
	keep, err := service.ParseEnvKeep([]byte(`["NO_COLOR"]`))
	if err != nil {
		t.Fatal(err)
	}
	decoders := service.SchemaDecoders(cat)
	maps.Copy(decoders, service.NativeDecoders(cat))
	state := t.TempDir()
	runs, logs = &walkRuns{}, &lockedBuffer{}
	srv, err := service.NewServer(&service.Config{Admission: local.NewAdmission(local.StaticPolicy(local.Policy{SvcUID: uid}), local.SystemAccounts()),
		Facts: hostfacts.Host{State: state}, Reads: newStatusDeps("", state, hostfacts.Host{State: state}, testOwners(t)), Verbs: verbs, Decoders: decoders, EnvKeep: keep, Natives: natives,
		CallLog: calllog.New(runs), Log: slog.New(slog.NewTextHandler(logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	sock = shortSocket(t)
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
	must(t, err)
	must(t, local.PassSenders(l))
	must(t, os.Chmod(sock, 0o666)) //nolint:gosec // the socket unit's SocketMode
	must(t, srv.Step(service.EvOpened))
	must(t, srv.Step(service.EvProbed))
	go func() { _ = srv.Serve(l) }()
	t.Cleanup(func() {
		srv.Stop()
		_ = l.Close()
	})
	return sock, runs, logs
}

// stubbed is natives with every handler replaced by one that answers ok: the pipeline is under test, not the verbs.
func stubbed(registry *service.Natives, handle service.Handler) *service.Natives {
	verbs := registry.Verbs()
	for i := range verbs {
		verbs[i].Handle = handle
	}
	natives, err := service.NewNatives(verbs...)
	if err != nil {
		panic(err)
	}
	return natives
}

// callNative sends the minimal valid call of a registered verb on the device d1 (the core's own verbs, which name none, on
// none) and returns what the caller heard.
func callNative(t *testing.T, sock, name string) reply {
	t.Helper()
	device := "d1"
	if strings.HasPrefix(name, "_") {
		device = ""
	}
	body, given := map[string]string{"tap": `{"x":10,"y":20}`, "swipe": `{"x1":200,"y1":700,"x2":200,"y2":300,"ms":300}`,
		"key": `{"name":"return","count":1}`, "type": `{"text":"hello","check":true,"verify":true}`, "tap-label": `{"label":"Next"}`,
		"record": `{"out":"/caller/take"}`, "expect": `{"visible":["Done"]}`}[name]
	if !given {
		body = `{}`
	}
	c := call(name, device, body, nil)
	w := dial(t, sock)
	switch name {
	case "add", "test": // an app folder's or the test products' tar comes in a descriptor
		input, err := os.CreateTemp(t.TempDir(), "app-*.tar")
		must(t, err)
		c.Args = json.RawMessage(`{"source":"/caller/Demo.app"}`)
		c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}
		if name == "test" {
			c.Args = json.RawMessage(`{"target":"/caller/Products/run.xctestrun"}`)
			c.FDs = []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}
		}
		ro, err := os.Open(input.Name()) //nolint:gosec // a fixture of this test
		must(t, err)
		must(t, w.Send(c, ro))
		_ = ro.Close()
		_ = input.Close()
	case "flow": // the flow's folder comes in a descriptor
		input, err := os.CreateTemp(t.TempDir(), "flow-*.tar")
		must(t, err)
		c.Args = json.RawMessage(`{"file":"/caller/flow.yaml","flow_root":"/caller"}`)
		c.FDs = []wire.FDSpec{{Name: "file", Kind: wire.FDInDir}}
		ro, err := os.Open(input.Name()) //nolint:gosec // a fixture of this test
		must(t, err)
		must(t, w.Send(c, ro))
		_ = ro.Close()
		_ = input.Close()
	case "push-file": // a file comes in a descriptor
		input, err := os.CreateTemp(t.TempDir(), "push-*.bin")
		must(t, err)
		c.Args = json.RawMessage(`{"app":"Demo","source":"/caller/f"}`)
		c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}
		ro, err := os.Open(input.Name()) //nolint:gosec // a fixture of this test
		must(t, err)
		must(t, w.Send(c, ro))
		_ = ro.Close()
		_ = input.Close()
	case "multitouch": // a gesture file comes in a descriptor
		input, err := os.CreateTemp(t.TempDir(), "gesture-*.json")
		must(t, err)
		_, err = input.WriteString(`[[[0,10,10],[300,20,20]]]`)
		must(t, err)
		c.Args = json.RawMessage(`{"path":"/caller/gesture.json"}`)
		c.FDs = []wire.FDSpec{{Name: "path", Kind: wire.FDInFile}}
		ro, err := os.Open(input.Name()) //nolint:gosec // a fixture of this test
		must(t, err)
		must(t, w.Send(c, ro))
		_ = ro.Close()
		_ = input.Close()
	default:
		must(t, w.Send(c))
	}
	return collect(t, w)
}

// Every verb the core registers goes through the one pipeline: a call-log row (or none, for the verbs calllog does not keep), one
// line naming who served it, and the admit, handler and record stages in the exit frame. A verb that registers cannot skip a stage.
func TestEveryRegisteredVerbRunsThePipeline(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	sock, runs, logs := walkBox(t, stubbed(registry, func(_ context.Context, req *service.Request) (service.Reply, error) {
		req.Stages.Add("stub", time.Millisecond)
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	}))
	for _, native := range registry.Verbs() {
		rowsBefore, linesBefore := len(runs.rows()), len(logs.lines())
		r := callNative(t, sock, native.Name)
		if r.exit == nil || r.exit.Code != 0 || r.exit.Error != nil {
			t.Errorf("%s: exit %+v, out %q, err %q", native.Name, r.exit, r.out, r.errText)
			continue
		}
		for _, stage := range []string{"admit", "handler", "record", "stub"} {
			if _, ok := r.exit.Timing.StagesNS[stage]; !ok {
				t.Errorf("%s: stages %v miss %s", native.Name, r.exit.Timing.StagesNS, stage)
			}
		}
		rows := runs.rows()[rowsBefore:]
		wantRows := 1
		if strings.HasPrefix(native.Name, "_") || native.Name == "status" {
			wantRows = 0 // the core's own verbs and status are not call records (calllog)
		}
		if len(rows) != wantRows || wantRows == 1 && !strings.Contains(rows[0], `"argv":["`+native.Name) {
			t.Errorf("%s: call-log rows %q, want %d", native.Name, rows, wantRows)
		}
		served := logs.lines()[linesBefore:]
		var line string
		for _, candidate := range served {
			if strings.Contains(candidate, "msg=served") {
				if line != "" {
					t.Errorf("%s: more than one served line: %q", native.Name, served)
				}
				line = candidate
			}
		}
		for _, want := range []string{"verb=" + native.Name, "by=go", "gate=" + native.Gate.String(), "repeat=" + native.Repeat.String(), "exit=0"} {
			if !strings.Contains(line, want) {
				t.Errorf("%s: served line %q misses %s", native.Name, line, want)
			}
		}
	}
}

// A handler that returns an error it did not render is answered as a device failure with a fixed message; the cause is only in the
// core's log. A *wire.Error is answered as it is, with the standard exit for its code. A panic is answered like the first.
func TestAHandlerThatFailsIsAnsweredByThePipeline(t *testing.T) {
	t.Parallel()
	failures := map[string]service.Handler{
		"look": func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Code: 99, Result: json.RawMessage(`{"ok":true}`)}, errors.New("secret detail at /var/lib/frostline")
		},
		"screenshot": func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{}, &wire.Error{Code: wire.CodeBusy, Message: "the device is busy", Effect: wire.EffectNone}
		},
		"ui-tree": func(context.Context, *service.Request) (service.Reply, error) { panic("boom") },
	}
	var verbs []service.Native
	for name, handle := range failures {
		verbs = append(verbs, service.Native{Name: name, Handle: handle, Usage: service.NoUsage, Repeat: service.ReadOnly, Gate: service.LateRead, Read: service.ReadRefused})
	}
	natives, err := service.NewNatives(verbs...)
	if err != nil {
		t.Fatal(err)
	}
	sock, runs, logs := walkBox(t, natives)
	for name, want := range map[string]struct {
		errCode wire.Code
		message string
		code    int
	}{
		"look":       {wire.CodeDeviceFailure, "the service failed while it served look", 20},
		"screenshot": {wire.CodeBusy, "the device is busy", 4},
		"ui-tree":    {wire.CodeDeviceFailure, "the service failed while it served ui-tree", 20},
	} {
		r := roundTrip(t, sock, call(name, "d1", `{}`, nil))
		if r.exit == nil || r.exit.Code != want.code || r.exit.Error == nil || r.exit.Error.Code != want.errCode ||
			r.exit.Error.Message != want.message || len(r.exit.Result) != 0 {
			t.Errorf("%s: %+v (%+v)", name, r.exit, r.exit.Error)
		}
		if strings.Contains(r.out+r.errText, "secret detail") || r.exit != nil && r.exit.Error != nil && strings.Contains(r.exit.Error.Message, "secret") {
			t.Errorf("%s: the cause reached the caller: %q %q", name, r.out, r.errText)
		}
	}
	if !strings.Contains(strings.Join(logs.lines(), "\n"), "secret detail at /var/lib/frostline") {
		t.Errorf("the cause of the failure is not in the core's log: %q", logs.lines())
	}
	if rows := runs.rows(); len(rows) != 3 {
		t.Errorf("a failed call still has its row: %q", rows)
	}
}

// REVIEW-1787 B1: `_runtime` is a step the core runs itself. Called through the socket it is an unknown command, whoever calls,
// and its handler (none) and the legacy CLI are never reached: the stubbed natives would answer ok for any verb they hold.
func TestTheRuntimeStepIsNoCommandAnyCallerCanName(t *testing.T) {
	t.Parallel()
	ran := make(chan string, 8)
	sock, _, _ := walkBox(t, stubbed(productionNatives(t), func(_ context.Context, req *service.Request) (service.Reply, error) {
		ran <- string(req.Verb)
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	}))
	for _, c := range []wire.Call{
		call("_runtime", "", `{"phase":"all-begin"}`, nil),
		call("_runtime", "d1", `{"phase":"finish","sid":"s1"}`, nil),
		call("_runtime", "d1", `{"phase":"begin","force":true}`, nil),
	} {
		r := roundTrip(t, sock, c)
		if r.exit == nil || r.exit.Code != 2 || r.exit.Error == nil || r.exit.Error.Code != wire.CodeUsage ||
			!strings.Contains(r.exit.Error.Message, "unknown command _runtime") {
			t.Errorf("%s %s: %+v (%+v)", c.Verb, c.Device, r.exit, r.exit.Error)
		}
	}
	select {
	case verb := <-ran:
		t.Fatalf("%s reached a handler", verb)
	default:
	}
}

// The read policies the core's own verbs declare are the late read gate's list: a screen read that declared ReadOwn would skip the
// gate, and nothing else would notice.
func TestTheCoresVerbsDeclareTheReadPolicyTheGateNeeds(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	want := []struct {
		verbs  []string
		policy service.ReadPolicy
	}{
		{[]string{"look", "screenshot", "ui-tree", "wait-for", "wait-stable", "find", "expect", "audio", "motion", "frame", "record"}, service.ReadRefused},
		{[]string{"status"}, service.ReadStatus},
		{[]string{"wait", "snapshot"}, service.ReadHanded},
		{[]string{"logs", "report", "autopsy", "doctor", "ps", "devices", "apps", "version"}, service.ReadOwn},
	}
	for _, group := range want {
		policy := group.policy
		for _, name := range group.verbs {
			native, ok := registry.Lookup(name)
			if !ok {
				continue // a verb the manifest does not call Go is not registered
			}
			if native.Read != policy {
				t.Errorf("%s declares read policy %s, the gate needs %s", name, native.Read, policy)
			}
		}
	}
	for _, name := range registry.Names() {
		if native, _ := registry.Lookup(name); native.Gate == service.LateRead && native.Read == service.ReadUndeclared {
			t.Errorf("%s is a late read with no read policy", name)
		}
	}
}
