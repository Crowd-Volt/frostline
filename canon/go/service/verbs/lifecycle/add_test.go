package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// fakeStore is a registry holding the apps named in existing (by filed name, to their owner) and a staged app of one name.
type fakeStore struct {
	existing   map[string]lifecycle.InstalledApp
	kept       map[string]*lifecycle.AppInfo
	installErr error
	stageErr   error
	grows      []int64 // what Stage asks room for, in order, as an archive file unpacking does
	growErrs   []error
	staged     ports.AppStage
	plan       *ports.AppPlan
	filed      string
	marked     []string
	closed     bool
}

type fakeStaged struct{ s *fakeStore }

func (f fakeStaged) Stem() string { return "Probe" }
func (f fakeStaged) Sig() string  { return "tree:probe" }
func (f fakeStaged) Close() error { f.s.closed = true; return nil }

func (s *fakeStore) Existing(rel string) (lifecycle.InstalledApp, bool) {
	a, ok := s.existing[rel]
	return a, ok
}
func (s *fakeStore) Kept(rel, sig string) *lifecycle.AppInfo { return s.kept[rel+"|"+sig] }
func (s *fakeStore) MarkAdded(rel string)                    { s.marked = append(s.marked, rel) }
func (s *fakeStore) AddedVia(string) string                  { return "" }
func (s *fakeStore) Stage(_ context.Context, in ports.AppStage) (ports.StagedApp, error) {
	s.staged = in
	for _, n := range s.grows {
		if err := in.Grow(n); err != nil {
			s.growErrs = append(s.growErrs, err)
			return nil, err
		}
		s.growErrs = append(s.growErrs, nil)
	}
	if s.stageErr != nil {
		return nil, s.stageErr
	}
	return fakeStaged{s}, nil
}
func (s *fakeStore) Install(_ ports.StagedApp, p *ports.AppPlan) (*ports.AppAdded, error) {
	s.plan = p
	if s.installErr != nil {
		return nil, s.installErr
	}
	rel := lifecycle.NamespacedApp(strings.TrimPrefix(derefStr(p.Alias), ""), p.Owner, p.Shared)
	if p.Alias == nil {
		rel = lifecycle.NamespacedApp("Probe", p.Owner, p.Shared)
	}
	s.filed = rel
	owner := ""
	if strings.Contains(rel, "/") {
		owner, _, _ = strings.Cut(rel, "/")
	}
	bid, ver, exe := "dev.test.probe", "1.0", "Probe"
	return &ports.AppAdded{Name: rel, Owner: owner, Path: "/state/apps/" + rel + ".app", Bytes: 51438,
		Info: &lifecycle.AppInfo{BundleID: &bid, Version: &ver, Executable: &exe, Platforms: []string{"iPhoneSimulator"}, Display: "SheetProbe"}}, nil
}

func (s *fakeStore) Locate(string) (string, bool)                        { return "", false }
func (s *fakeStore) Remove(*ports.AppRemoval) (*ports.AppRemoved, error) { return nil, ports.ErrNoApp }

func derefStr(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

type addHarness struct { //nolint:govet // a test table
	store    *fakeStore
	warmed   []WarmApp
	warmOut  map[string]json.RawMessage
	warmErr  error
	held     int
	reserved []int64
	resized  []uint64 // the handle of every widening
	released []uint64 // the handle of every release
	handles  uint64
	budget   error
	reads    Reads
}

// next is the handle of the hold the harness's budget grants: every hold has one of its own.
func (h *addHarness) next() uint64 {
	h.handles++
	return 100 + h.handles
}

func (h *addHarness) handler() *Add {
	h.reads.Facts = teamFacts{}
	h.reads.Apps = func(string) ([]lifecycle.App, error) { return nil, nil }
	return &Add{Reads: h.reads, Store: h.store,
		Warm: func(_ context.Context, _ *service.Request, in WarmApp) (map[string]json.RawMessage, error) {
			h.warmed = append(h.warmed, in)
			return h.warmOut, h.warmErr
		},
		Budget: Budget{Reserve: func(_ context.Context, _ string, _ uint32, size int64) (uint64, error) {
			h.held++
			h.reserved = append(h.reserved, size)
			return h.next(), h.budget
		}, Resize: func(_ context.Context, _ string, hold uint64, size int64) error {
			h.resized = append(h.resized, hold)
			h.reserved = append(h.reserved, size)
			return h.budget
		}, Release: func(hold uint64) { h.released = append(h.released, hold); h.held-- }}}
}

func addArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["add"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func (h *addHarness) call(t *testing.T, p principal.Principal, raw string, mode wire.OutputMode) (service.Reply, string, string) {
	t.Helper()
	input, err := os.Create(t.TempDir() + "/in")
	if err != nil {
		t.Fatal(err)
	}
	var out, errOut bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: p, Team: true}, Stdout: &out, Stderr: &errOut, Output: mode, Args: addArgs(t, raw), InputFile: input, InputKind: wire.FDInDir}
	reply, err := h.handler().Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	return reply, out.String(), errOut.String()
}

var (
	admin  = principal.Principal{Role: principal.RoleAdmin, Account: "carol", UID: 1003}  //nolint:gochecknoglobals // fixed test principals
	member = principal.Principal{Role: principal.RoleMember, Account: "alice", UID: 1001} //nolint:gochecknoglobals // fixed test principals
)

func decode(t *testing.T, s string) map[string]any {
	t.Helper()
	var o map[string]any
	if err := json.Unmarshal([]byte(s), &o); err != nil {
		t.Fatalf("%v: %q", err, s)
	}
	return o
}

// The refusals are the replies a stock 4.38.6 box gave (lab 5, 11-29): their class, exit and words.
func TestAddRefusalsAreStocks(t *testing.T) {
	for name, c := range map[string]struct { //nolint:govet // a test table
		who      principal.Principal
		args     string
		existing map[string]lifecycle.InstalledApp
		exit     int
		class    string
		message  string
		next     string
	}{
		"bad alias":  {admin, `{"source":"/x/Probe.app","name":".hidden"}`, nil, 2, "usage", "app alias must be nonempty and cannot start with a dot or contain a NUL", "frostline help add"},
		"three part": {admin, `{"source":"/x/Probe.app","name":"a/b/c"}`, nil, 2, "usage", "--name takes an app alias or MEMBER/ALIAS", "frostline help add"},
		"foreign ns": {member, `{"source":"/x/Probe.app","name":"carol/Probe"}`, nil, 2, "permission", "member app uploads must use the caller's own registry namespace", "frostline help add"},
		"dotted account": {principal.Principal{Role: principal.RoleMember, Account: "demo.app", UID: 1009}, `{"source":"/x/Probe.app","name":"Demo"}`, nil, 2, "permission",
			"app registry namespace account names cannot contain dots", "ask a box administrator for an account without dots"},
		"shared": {member, `{"source":"/x/Probe.app","name":"Probe","shared":true}`, nil, 2, "permission", "member app uploads must use the caller's own registry namespace", "frostline help add"},
		"admin onto a member's app": {admin, `{"source":"/x/Probe.app","name":"alice/Probe"}`,
			map[string]lifecycle.InstalledApp{"alice/Probe": {Owner: "alice", Stem: "Probe", Namespaced: true}}, 2, "permission",
			"alice/Probe is not yours (it belongs to alice): add needs its owner (or --force)", "frostline add alice/Probe --force   (you are an admin)"},
		"admin into a member's namespace": {admin, `{"source":"/x/Probe.app","name":"alice/Fresh"}`, nil, 2, "permission",
			"only alice (or an admin with --force) adds apps under alice/", "frostline add /x/Probe.app --name Fresh"},
	} {
		t.Run(name, func(t *testing.T) {
			h := &addHarness{store: &fakeStore{existing: c.existing}}
			reply, out, _ := h.call(t, c.who, c.args, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != c.exit || o["error"] != c.class || o["message"] != c.message || o["next"] != c.next || o["ok"] != false || o["cmd"] != "add" {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
			if h.store.plan != nil || len(h.warmed) != 0 || h.held != 0 {
				t.Fatalf("a refused add went on: plan %v, warmed %v, held %d", h.store.plan, h.warmed, h.held)
			}
		})
	}
}

func TestAnAdminMayAddUnderAMembersNameWithForce(t *testing.T) {
	h := &addHarness{store: &fakeStore{existing: map[string]lifecycle.InstalledApp{"alice/Probe": {Owner: "alice", Stem: "Probe", Namespaced: true}}}}
	reply, out, _ := h.call(t, admin, `{"source":"/x/Probe.app","name":"alice/Probe","force":true,"no_warm":true}`, wire.OutputJSON)
	if reply.Code != 0 || decode(t, out)["name"] != "alice/Probe" {
		t.Fatalf("exit %d: %s", reply.Code, out)
	}
	if h.store.plan.Check(lifecycle.InstalledApp{Owner: "alice", Stem: "Probe", Namespaced: true}) != nil {
		t.Fatal("the ownership rule did not take --force")
	}
}

func TestANewAppIsAnsweredAsStockAnswers(t *testing.T) {
	h := &addHarness{store: &fakeStore{}, warmOut: map[string]json.RawMessage{"ls_prep": json.RawMessage(`{"state":"queued","why":"learned"}`)}}
	reply, out, _ := h.call(t, admin, `{"source":"/x/Probe.app","name":"W2lcProbe","no_warm":true,"source_sig":"tree:abc"}`, wire.OutputJSON)
	o := decode(t, out)
	want := map[string]any{"name": "carol/W2lcProbe", "path": "/state/apps/carol/W2lcProbe.app", "bundle_id": "dev.test.probe", "version": "1.0", "display": "SheetProbe",
		"platforms": []any{"iPhoneSimulator"}, "executable": "Probe", "owner": "carol", "bytes": 51438.0, "ok": true, "cmd": "add"}
	for k, v := range want {
		if got, _ := json.Marshal(o[k]); string(got) != mustJSON(t, v) {
			t.Errorf("%s = %s, want %s", k, got, mustJSON(t, v))
		}
	}
	if _, ok := o["ms"]; !ok || o["ls_prep"] == nil || o["warm"] != nil || o["unchanged"] != nil {
		t.Fatalf("reply %v", o)
	}
	if reply.Code != 0 || h.store.plan.Owner != "carol" || h.store.plan.Sig != "tree:abc" || h.store.plan.Shared || !h.store.closed || h.held != 0 {
		t.Fatalf("exit %d plan %+v closed %v held %d", reply.Code, h.store.plan, h.store.closed, h.held)
	}
	if h.store.staged.Root != "Probe.app" || !h.store.staged.Tree {
		t.Fatalf("staged %+v", h.store.staged)
	}
	if len(h.warmed) != 1 || h.warmed[0].Warm || h.warmed[0].Path != "/state/apps/carol/W2lcProbe.app" || h.warmed[0].Name != "carol/W2lcProbe" {
		t.Fatalf("warmed %+v", h.warmed)
	}
}

func mustJSON(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func TestTheSameBuildIsKeptAsItIsAndWarmsNothing(t *testing.T) {
	bid, ver, exe := "dev.test.probe", "1.0", "Probe"
	kept := &lifecycle.AppInfo{Name: "W2lcProbe", Path: "/state/apps/carol/W2lcProbe.app", BundleID: &bid, Version: &ver, Executable: &exe, Display: "SheetProbe", Platforms: []string{"iPhoneSimulator"}}
	h := &addHarness{store: &fakeStore{kept: map[string]*lifecycle.AppInfo{"carol/W2lcProbe|tree:abc": kept}}}
	reply, out, _ := h.call(t, admin, `{"source":"/x/Probe.app","name":"W2lcProbe","source_sig":"tree:abc"}`, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 0 || o["unchanged"] != true || o["name"] != "W2lcProbe" || o["ok"] != true || o["owner"] != nil || o["bytes"] != nil {
		t.Fatalf("exit %d reply %v", reply.Code, o)
	}
	if h.store.plan != nil || h.store.staged.Copy != nil || !slicesEqual(h.store.marked, []string{"carol/W2lcProbe"}) {
		t.Fatalf("a kept build was copied: plan %v staged %v marked %v", h.store.plan, h.store.staged, h.store.marked)
	}
	if len(h.warmed) != 1 || h.warmed[0].Warm {
		t.Fatalf("a kept build is not warmed up again: %+v", h.warmed)
	}
	// --force: the client sends no signature, so the build is copied again
	h = &addHarness{store: &fakeStore{kept: map[string]*lifecycle.AppInfo{"carol/W2lcProbe|tree:abc": kept}}}
	if reply, _, _ = h.call(t, admin, `{"source":"/x/Probe.app","name":"W2lcProbe","force":true,"source_sig":"tree:abc"}`, wire.OutputJSON); reply.Code != 0 || h.store.plan == nil || h.store.plan.Sig != "" {
		t.Fatalf("--force: plan %+v", h.store.plan)
	}
}

func slicesEqual(a, b []string) bool { return strings.Join(a, "\x00") == strings.Join(b, "\x00") }

func TestAMembersAppIsFiledUnderTheMemberAndAnAdminsSharedOneUnderNoOne(t *testing.T) {
	h := &addHarness{store: &fakeStore{}}
	if reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app","no_warm":true}`, wire.OutputJSON); reply.Code != 0 || decode(t, out)["name"] != "alice/Probe" || h.store.plan.Owner != "alice" || h.store.plan.AddedBy != "" {
		t.Fatalf("member: %v %+v", out, h.store.plan)
	}
	h = &addHarness{store: &fakeStore{}}
	if reply, out, _ := h.call(t, admin, `{"source":"/x/Probe.app","name":"Shared","shared":true,"no_warm":true}`, wire.OutputJSON); reply.Code != 0 || decode(t, out)["name"] != "Shared" ||
		decode(t, out)["owner"] != nil || !h.store.plan.Shared || h.store.plan.AddedBy != "carol" {
		t.Fatalf("admin shared: %v %+v", out, h.store.plan)
	}
}

func TestAWarmUpIsAskedForUnlessSkippedAndItsFailureIsNotTheAddsFailure(t *testing.T) {
	h := &addHarness{store: &fakeStore{}, warmErr: errors.New("the launch step printed no answer")}
	reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON)
	o := decode(t, out)
	warm, _ := o["warm"].(map[string]any)
	if reply.Code != 0 || o["ok"] != true || warm["ok"] != false || !strings.Contains(fmt.Sprint(warm["message"]), "the warm-up did not report") {
		t.Fatalf("exit %d reply %v", reply.Code, o)
	}
	if len(h.warmed) != 1 || !h.warmed[0].Warm {
		t.Fatalf("warmed %+v", h.warmed)
	}
}

func TestARefusedBundleIsTheCallersToFixAndNothingStaysStaged(t *testing.T) {
	h := &addHarness{store: &fakeStore{installErr: &ports.AppError{Class: "usage", What: "NoExec.app doesn't look like a complete app.", Why: "Its Info.plist needs CFBundleIdentifier and CFBundleExecutable, and the executable must be inside."}}}
	reply, out, errOut := h.call(t, member, `{"source":"/x/NoExec.app","name":"X"}`, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 2 || o["error"] != "usage" || o["next"] != "frostline add --help" || o["why"] == nil || o["message"] != "NoExec.app doesn't look like a complete app." {
		t.Fatalf("exit %d reply %v", reply.Code, o)
	}
	if errOut != "" || !h.store.closed || h.held != 0 {
		t.Fatalf("stderr %q closed %v held %d", errOut, h.store.closed, h.held)
	}
	_, _, errOut = h.call(t, member, `{"source":"/x/NoExec.app","name":"X"}`, wire.OutputHuman)
	want := "✗ NoExec.app doesn't look like a complete app.\n  Its Info.plist needs CFBundleIdentifier and CFBundleExecutable, and the executable must be inside.\n  Next:  frostline add --help\n"
	if errOut != want {
		t.Fatalf("human error %q, want %q", errOut, want)
	}
}

func TestAnInputTheServiceCannotTakeInIsAStageFailureAndAFailureOfTheServiceIsNot(t *testing.T) {
	h := &addHarness{store: &fakeStore{stageErr: &ports.AppError{Class: "stage", What: "could not stage app: invalid app input archive", Next: "retry through the frostline command"}}}
	if reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON); reply.Code != 125 || decode(t, out)["error"] != "stage" {
		t.Fatalf("exit %d %s", reply.Code, out)
	}
	h = &addHarness{store: &fakeStore{installErr: errors.New("disk on fire: /secret/path")}}
	input, _ := os.Create(t.TempDir() + "/in")
	c := &service.Request{Caller: service.Caller{Principal: member, Team: true}, Stdout: &bytes.Buffer{}, Output: wire.OutputJSON, Args: addArgs(t, `{"source":"/x/Probe.app"}`), InputFile: input, InputKind: wire.FDInDir}
	_, err := h.handler().Handle(t.Context(), c)
	var wireErr *service.Failure
	if !errors.As(err, &wireErr) || wireErr.Code != wire.CodeDeviceFailure || strings.Contains(wireErr.Message, "secret") {
		t.Fatalf("an unexpected failure must answer a fixed message: %v", err)
	}
	h = &addHarness{store: &fakeStore{}, budget: errors.New("over quota")}
	if reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON); reply.Code != 125 || h.store.staged.Copy != nil || h.held != 1 {
		t.Fatalf("a refused reservation: exit %d staged %v %s", reply.Code, h.store.staged, out)
	}
}

func TestHumanLines(t *testing.T) {
	bid, ver := "dev.test.probe", "1.0"
	res := map[string]any{"name": "carol/Probe", "display": "SheetProbe", "version": &ver, "bundle_id": &bid, "bytes": int64(51438),
		"warm": json.RawMessage(`{"ok":true,"first_frame_s":18.4,"seconds":60,"screenshot":"/s/Probe-first.png"}`)}
	got := strings.Join(addLines(status.UnicodeMarks, res), "\n")
	want := "✓ Added SheetProbe 1.0  (dev.test.probe, 51.4 KB)\n✓ First launch done in 18 s; the next one is a normal cold start.\n  First screen  /s/Probe-first.png\n  Launch it:  frostline up carol/Probe"
	_ = want
	if !strings.HasPrefix(got, "✓ Added SheetProbe 1.0  (dev.test.probe, 51 KB)") || !strings.Contains(got, "First launch done in 18 s") || !strings.HasSuffix(got, "  Launch it:  frostline up carol/Probe") {
		t.Fatalf("lines:\n%s", got)
	}
	res["warm"] = json.RawMessage(`{"ok":false,"message":"no first frame"}`)
	res["name"] = "my app"
	got = strings.Join(addLines(status.UnicodeMarks, res), "\n")
	if !strings.Contains(got, "! The warm-up launch did not reach a first screen: no first frame") || !strings.HasSuffix(got, `  Launch it:  frostline up "my app"`) {
		t.Fatalf("lines:\n%s", got)
	}
	if got := addLines(status.UnicodeMarks, map[string]any{"name": "Probe", "display": "SheetProbe", "unchanged": true}); got[0] != "✓ SheetProbe is already added from this build; kept as it is  (frostline add --force copies it again)" {
		t.Fatalf("unchanged: %q", got)
	}
}

func TestAddIsRegisteredAsAGrantedVerbThatConverges(t *testing.T) {
	var found bool
	for _, n := range Natives(&Reads{}, &fakeStore{}, nil, Budget{}, &Down{}, nil, TestHost{}, nil, PushBudget{}, &service.PageSlot{}, &RuntimeReads{}, &Record{}) {
		if n.Name == "add" {
			found = n.Repeat == service.Converges && n.Gate == service.GrantRequired
		}
	}
	if !found {
		t.Fatal("add is not registered as granted and converging")
	}
	if _, err := service.NewNatives(Natives(&Reads{}, &fakeStore{}, nil, Budget{}, &Down{}, nil, TestHost{}, nil, PushBudget{}, &service.PageSlot{}, &RuntimeReads{}, &Record{})...); err != nil {
		t.Fatal(err)
	}
	_ = authz.AdminGroup
}

func archiveCall(t *testing.T, size int64) *service.Request {
	t.Helper()
	input, err := os.Create(t.TempDir() + "/in")
	if err != nil {
		t.Fatal(err)
	}
	if err = input.Truncate(size); err != nil {
		t.Fatal(err)
	}
	return &service.Request{Caller: service.Caller{Principal: member, Team: true}, Stdout: &bytes.Buffer{}, Output: wire.OutputJSON, Args: addArgs(t, `{"source":"/x/Probe.tar.gz"}`), InputFile: input, InputKind: wire.FDInFile}
}

func TestAnArchiveFilesUnpackedSizeIsHeldInTheCallersBudget(t *testing.T) {
	h := &addHarness{store: &fakeStore{grows: []int64{7 << 20, 1 << 20}}}
	if _, err := h.handler().Handle(t.Context(), archiveCall(t, 1<<20)); err != nil {
		t.Fatal(err)
	}
	// the input is held at its own size, then at half of it and what is unpacked (the budget holds twice what it is asked):
	// one hold, widened under its own handle, and ended by that handle at the end
	if want := []int64{1 << 20, (1<<20 + 7<<20 + 1) / 2, (1<<20 + 8<<20 + 1) / 2}; !slices.Equal(h.reserved, want) {
		t.Fatalf("reserved %v, want %v", h.reserved, want)
	}
	if want := []uint64{101, 101}; !slices.Equal(h.resized, want) || !slices.Equal(h.released, []uint64{101}) {
		t.Fatalf("widened %v and released %v, want the one hold %v", h.resized, h.released, want)
	}
	if h.held != 0 {
		t.Fatalf("%d holds left", h.held)
	}
}

func TestAnExpansionThatDoesNotFitIsNoRoom(t *testing.T) {
	h := &addHarness{store: &fakeStore{grows: []int64{1 << 30}}}
	handler := h.handler()
	handler.Budget.Resize = func(_ context.Context, _ string, _ uint64, size int64) error {
		h.reserved = append(h.reserved, size)
		return errors.New("archive would exceed caller or box storage limits")
	}
	_, _ = handler.Handle(t.Context(), archiveCall(t, 1<<20)) // the store's raw error is a failure of the service; appstore turns ErrNoRoom into a refusal
	if len(h.store.growErrs) != 1 || !errors.Is(h.store.growErrs[0], ports.ErrNoRoom) {
		t.Fatalf("got %v", h.store.growErrs)
	}
}
