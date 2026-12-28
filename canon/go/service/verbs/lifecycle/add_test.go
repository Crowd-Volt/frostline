package lifecycleverbs

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// fakeStore is a registry holding the apps named in existing (by filed name, to their owner) and a staged app of one name.
type fakeStore struct {
	existing   map[string]lifecycle.InstalledApp
	kept       map[string]*lifecycle.AppInfo
	same       map[string]*ports.AppAdded
	needs      map[string]string          // an app filed as KEY, or a copy in the folder KEY, runs only on the runtime with that setup key
	copies     map[string]string          // the launches' copies: folder to receipt
	now        map[string]*ports.AppAdded // what is filed at a path
	sig        string                     // and its signature
	sigs       map[string]string          // or by path
	let        []string                   // and those a launch held and let go
	noShared   *ports.AppError
	installErr error
	stageErr   error
	grows      []int64 // what Stage asks room for, in order, as an archive file unpacking does
	growErrs   []error
	staged     ports.AppStage
	plan       *ports.AppPlan
	filed      string
	marked     []string
	entries    int // what Stage tells of a folder before it writes it: 0, nothing
	held       int // how often HoldFiled held one
	replaced   int // how often another build is filed while Signature reads
	closed     bool
}

func (s *fakeStore) SharedRefusal() *ports.AppError { return s.noShared }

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

// notSetUp is an iOS that this machine does not have, and what the store says of an app that needs it.
const notSetUp, rebuildLower = "99.0", "rebuild it for a lower iOS, then add the .app"

func (s *fakeStore) CheckRuns(rel, runtime string, start ports.Starting) *ports.AppError {
	needs := s.needs[rel]
	if needs == "" || needs == runtime {
		return nil
	}
	step := nextstep.Words(rebuildLower)
	if needs != notSetUp {
		step = start(rel, "--runtime", needs)
	}
	return &ports.AppError{Class: "usage", What: rel + " needs " + needs + ".", Why: "it is too new", Step: step}
}
func (s *fakeStore) HoldCopy(_ context.Context, dir, receipt string) (func(), bool) {
	return func() { s.let = append(s.let, dir) }, receipt != "" && s.copies[dir] == receipt
}
func (s *fakeStore) HoldFiled(path string) *ports.AppAdded {
	if s.now[path] != nil {
		s.held++
	}
	return s.now[path]
}
func (s *fakeStore) Signature(filed *ports.AppAdded) string {
	if s.replaced > 0 {
		s.replaced--
		return ""
	}
	return cmp.Or(s.sigs[filed.Path], s.sig)
}

func (s *fakeStore) SameBuild(rel string, _ ports.StagedApp) *ports.AppAdded {
	return s.same[rel]
}
func (s *fakeStore) Stage(_ context.Context, in ports.AppStage) (ports.StagedApp, error) {
	s.staged = in
	if s.entries != 0 {
		if err := in.Admit(s.entries); err != nil {
			return nil, err
		}
	}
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
	counted  []int    // the entries of every hold and widening that says them, -1 where the hold is the size's worst
	fits     error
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
	h.reads.Apps = func() ([]lifecycle.App, error) { return nil, nil }
	return &Add{Reads: h.reads, Store: h.store,
		Warm: func(_ context.Context, _ *service.Request, in WarmApp) (map[string]json.RawMessage, error) {
			h.warmed = append(h.warmed, in)
			return h.warmOut, h.warmErr
		},
		Budget: Budget{Reserve: func(_ context.Context, _ string, _ uint32, size int64, entries int) (uint64, error) {
			h.held++
			h.counted = append(h.counted, entries)
			h.reserved = append(h.reserved, size)
			return h.next(), h.budget
		}, Resize: func(_ context.Context, _ string, hold uint64, size int64) error {
			h.resized = append(h.resized, hold)
			h.reserved = append(h.reserved, size)
			return h.budget
		}, Fit: func(_ context.Context, _ string, hold uint64, size int64, entries int) error {
			h.resized = append(h.resized, hold)
			h.reserved, h.counted = append(h.reserved, size), append(h.counted, entries)
			return h.fits
		}, Release: func(hold uint64) { h.released = append(h.released, hold); h.held-- }}}
}

func addArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["app add"](json.RawMessage(raw))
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
	c := &service.Request{Caller: service.Caller{Principal: p}, Stdout: &out, Stderr: &errOut, Output: mode, Args: addArgs(t, raw), InputFile: input, InputKind: wire.FDInDir}
	reply, err := h.handler().Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	return reply, out.String(), errOut.String()
}

var (
	admin  = principal.Principal{Account: "carol", UID: 1003} //nolint:gochecknoglobals // fixed test principals
	member = principal.Principal{Account: "alice", UID: 1001} //nolint:gochecknoglobals // fixed test principals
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
		"bad alias":  {admin, `{"source":"/x/Probe.app","name":".hidden"}`, nil, 2, "usage", "app alias must be nonempty and cannot start with a dot or contain a NUL", "frostline app add --help"},
		"three part": {admin, `{"source":"/x/Probe.app","name":"a/b/c"}`, nil, 2, "usage", "--name takes an app alias or MEMBER/ALIAS", "frostline app add --help"},
	} {
		t.Run(name, func(t *testing.T) {
			h := &addHarness{store: &fakeStore{existing: c.existing}}
			reply, out, _ := h.call(t, c.who, c.args, wire.OutputJSON)
			o := decode(t, out)
			if reply.Code != c.exit || o["error"] != c.class || o["message"] != c.message || o["next"] != c.next || o["ok"] != false || o["cmd"] != "app add" {
				t.Fatalf("exit %d, reply %v", reply.Code, o)
			}
			if h.store.plan != nil || len(h.warmed) != 0 || h.held != 0 {
				t.Fatalf("a refused add went on: plan %v, warmed %v, held %d", h.store.plan, h.warmed, h.held)
			}
		})
	}
}

func TestANewAppIsAnsweredAsStockAnswers(t *testing.T) {
	h := &addHarness{store: &fakeStore{}, warmOut: map[string]json.RawMessage{"ls_prep": json.RawMessage(`{"state":"queued","why":"learned"}`)}}
	reply, out, _ := h.call(t, admin, `{"source":"/x/Probe.app","name":"W2lcProbe","no_warm":true,"source_sig":"tree:abc"}`, wire.OutputJSON)
	o := decode(t, out)
	want := map[string]any{"name": "W2lcProbe", "path": "/state/apps/W2lcProbe.app", "bundle_id": "dev.test.probe", "version": "1.0", "display": "SheetProbe",
		"platforms": []any{"iPhoneSimulator"}, "executable": "Probe", "bytes": 51438.0, "ok": true, "cmd": "app add"}
	for k, v := range want {
		if got, _ := json.Marshal(o[k]); string(got) != mustJSON(t, v) {
			t.Errorf("%s = %s, want %s", k, got, mustJSON(t, v))
		}
	}
	if _, ok := o["ms"]; !ok || o["ls_prep"] == nil || o["warm"] != nil || o["unchanged"] != nil {
		t.Fatalf("reply %v", o)
	}
	if reply.Code != 0 || h.store.plan.Sig != "tree:abc" || h.store.plan.Shared || !h.store.closed || h.held != 0 {
		t.Fatalf("exit %d plan %+v closed %v held %d", reply.Code, h.store.plan, h.store.closed, h.held)
	}
	if h.store.staged.Root != "Probe.app" || !h.store.staged.Tree {
		t.Fatalf("staged %+v", h.store.staged)
	}
	if len(h.warmed) != 1 || h.warmed[0].Warm || h.warmed[0].Path != "/state/apps/W2lcProbe.app" || h.warmed[0].Name != "W2lcProbe" {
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
	kept := &lifecycle.AppInfo{Name: "W2lcProbe", Path: "/state/apps/W2lcProbe.app", BundleID: &bid, Version: &ver, Executable: &exe, Display: "SheetProbe", Platforms: []string{"iPhoneSimulator"}}
	h := &addHarness{store: &fakeStore{kept: map[string]*lifecycle.AppInfo{"W2lcProbe|tree:abc": kept}}}
	reply, out, _ := h.call(t, admin, `{"source":"/x/Probe.app","name":"W2lcProbe","source_sig":"tree:abc"}`, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 0 || o["unchanged"] != true || o["name"] != "W2lcProbe" || o["ok"] != true || o["owner"] != nil || o["bytes"] != nil {
		t.Fatalf("exit %d reply %v", reply.Code, o)
	}
	if h.store.plan != nil || h.store.staged.Copy != nil || !slicesEqual(h.store.marked, []string{"W2lcProbe"}) {
		t.Fatalf("a kept build was copied: plan %v staged %v marked %v", h.store.plan, h.store.staged, h.store.marked)
	}
	if len(h.warmed) != 1 || h.warmed[0].Warm {
		t.Fatalf("a kept build is not warmed up again: %+v", h.warmed)
	}
	// --force: the client sends no signature, so the build is copied again
	h = &addHarness{store: &fakeStore{kept: map[string]*lifecycle.AppInfo{"W2lcProbe|tree:abc": kept}}}
	if reply, _, _ = h.call(t, admin, `{"source":"/x/Probe.app","name":"W2lcProbe","force":true,"source_sig":"tree:abc"}`, wire.OutputJSON); reply.Code != 0 || h.store.plan == nil || h.store.plan.Sig != "" {
		t.Fatalf("--force: plan %+v", h.store.plan)
	}
}

func slicesEqual(a, b []string) bool { return strings.Join(a, "\x00") == strings.Join(b, "\x00") }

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

// An app that was added and then died at its first start: a reader of the answer's beginning knows it, by its words and not by a
// field inside `warm`. The add itself went well, so ok and the exit stay.
func TestAnAppThatDoesNotStartSaysSoFirst(t *testing.T) {
	const why = "app exited before first UI: dyld: Library not loaded: @rpath/GreensKit.framework/GreensKit"
	h := &addHarness{store: &fakeStore{}, warmOut: map[string]json.RawMessage{"warm": json.RawMessage(
		`{"ok":false,"error":"launch-failed","message":"` + why + `. The warm-up session has ended.","run":"/state/runs/r-1","seconds":9}`)}}
	reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON)
	if head := `{"ok":true,"starts":false,"why":"` + why + `","next":"frostline autopsy --run r-1",`; reply.Code != 0 || !strings.HasPrefix(out, head) {
		t.Fatalf("exit %d, the answer begins %.240s", reply.Code, out)
	}
	if o := decode(t, out); o["name"] != "alice/Probe" && o["name"] != "Probe" || o["warm"] == nil || o["cmd"] != "app add" {
		t.Fatalf("the app's own facts are gone: %v", o)
	}
	_, out, _ = h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputHuman)
	lines := strings.Split(strings.TrimSpace(out), "\n")
	if !strings.HasPrefix(lines[0], "! Added ") || lines[1] != "  It does not start: "+why || lines[2] != "  Next:  frostline autopsy --run r-1" || strings.Contains(out, "Launch it") {
		t.Fatalf("lines:\n%s", out)
	}
	for name, warm := range map[string]string{
		"no phone was free": `{"ok":false,"error":"busy","message":"every device is in use"}`,
		"it was skipped":    `{"skipped":"another app is running"}`,
		"it started":        `{"ok":true,"seconds":9}`,
	} {
		h.warmOut["warm"] = json.RawMessage(warm)
		if _, out, _ := h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON); strings.Contains(out, `"starts"`) {
			t.Errorf("%s: %s", name, out)
		}
	}
}

func TestARefusedBundleIsTheCallersToFixAndNothingStaysStaged(t *testing.T) {
	h := &addHarness{store: &fakeStore{installErr: &ports.AppError{Class: "usage", What: "NoExec.app doesn't look like a complete app.", Why: "Its Info.plist needs CFBundleIdentifier and CFBundleExecutable, and the executable must be inside."}}}
	reply, out, errOut := h.call(t, member, `{"source":"/x/NoExec.app","name":"X"}`, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 2 || o["error"] != "usage" || o["next"] != "frostline app add --help" || o["why"] == nil || o["message"] != "NoExec.app doesn't look like a complete app." {
		t.Fatalf("exit %d reply %v", reply.Code, o)
	}
	if errOut != "" || !h.store.closed || h.held != 0 {
		t.Fatalf("stderr %q closed %v held %d", errOut, h.store.closed, h.held)
	}
	_, _, errOut = h.call(t, member, `{"source":"/x/NoExec.app","name":"X"}`, wire.OutputHuman)
	want := "✗ NoExec.app doesn't look like a complete app.\n  Its Info.plist needs CFBundleIdentifier and CFBundleExecutable, and the executable must be inside.\n  Next:  frostline app add --help\n"
	if errOut != want {
		t.Fatalf("human error %q, want %q", errOut, want)
	}
}

func TestAnInputTheServiceCannotTakeInIsAStageFailureAndAFailureOfTheServiceIsNot(t *testing.T) {
	h := &addHarness{store: &fakeStore{stageErr: &ports.AppError{Class: "stage", What: "could not stage app: invalid app input archive"}}}
	if reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON); reply.Code != 125 || decode(t, out)["error"] != "stage" {
		t.Fatalf("exit %d %s", reply.Code, out)
	}
	h = &addHarness{store: &fakeStore{installErr: errors.New("disk on fire: /secret/path")}}
	input, _ := os.Create(t.TempDir() + "/in")
	c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &bytes.Buffer{}, Output: wire.OutputJSON, Args: addArgs(t, `{"source":"/x/Probe.app"}`), InputFile: input, InputKind: wire.FDInDir}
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
		"warm": json.RawMessage(`{"ok":true,"first_frame_s":18.4,"waited_s":24.2,"seconds":60,"screenshot":"/s/Probe-first.png"}`)}
	got := strings.Join(addLines(status.UnicodeMarks, res), "\n")
	// the screenshot is a file on the box, so only --json names it
	if want := "✓ Added SheetProbe 1.0  (dev.test.probe, 51 KB)\n✓ First launch done in 24 s; the next one is a normal cold start.\n  Launch it:  frostline up carol/Probe"; got != want {
		t.Fatalf("lines:\n%s", got)
	}
	res["warm"] = json.RawMessage(`{"ok":true,"first_frame_s":18.4,"seconds":60}`) // no word of the wait: the whole step, never the launch's own clock
	if got = strings.Join(addLines(status.UnicodeMarks, res), "\n"); !strings.Contains(got, "First launch done in 1m 00s;") {
		t.Fatalf("lines:\n%s", got)
	}
	res["warm"] = json.RawMessage(`{"ok":false,"message":"no first frame"}`)
	res["name"] = "my app"
	got = strings.Join(addLines(status.UnicodeMarks, res), "\n")
	if !strings.Contains(got, "! The warm-up launch did not reach a first screen: no first frame") || !strings.HasSuffix(got, `  Launch it:  frostline up 'my app'`) {
		t.Fatalf("lines:\n%s", got)
	}
	res["name"] = "$(id)" // a .app folder's name or --name, pasted into a shell: quoted as shlex.quote does
	got = strings.Join(addLines(status.UnicodeMarks, res), "\n")
	if !strings.Contains(got, "  Next:  frostline up '$(id)'\n  Hint:  when it draws nothing either, autopsy says why\n") || !strings.HasSuffix(got, "  Launch it:  frostline up '$(id)'") {
		t.Fatalf("lines:\n%s", got)
	}
	res["unchanged"] = true
	if got = strings.Join(addLines(status.UnicodeMarks, res), "\n"); !strings.HasSuffix(got, "  Launch it:  frostline up '$(id)'") {
		t.Fatalf("unchanged lines:\n%s", got)
	}
	delete(res, "unchanged")
	if got := addLines(status.UnicodeMarks, map[string]any{"name": "Probe", "display": "SheetProbe", "unchanged": true}); got[0] != "✓ SheetProbe is already added from this build; kept as it is  (frostline app add --force copies it again)" {
		t.Fatalf("unchanged: %q", got)
	}
	bare := map[string]any{"name": "Probe", "version": (*string)(nil), "bundle_id": &bid, "bytes": int64(51438)}
	if got := addLines(status.UnicodeMarks, bare); got[0] != "✓ Added Probe  (dev.test.probe, 51 KB)" {
		t.Fatalf("no version: %q", got)
	}
	shared := map[string]any{"name": "cv-r2", "version": &ver, "bundle_id": &bid, "bytes": int64(210e6), "shared_bytes": int64(179e6)}
	if got := addLines(status.UnicodeMarks, shared); got[0] != "✓ Added cv-r2 1.0  (dev.test.probe, 210 MB, 179 MB of it shared with apps already here)" {
		t.Fatalf("shared: %q", got)
	}
}

func TestAddIsRegisteredAsAVerbThatConverges(t *testing.T) {
	var found bool
	for _, n := range testFamily().Verbs {
		if n.Name == "app add" {
			found = n.Repeat == service.Converges
		}
	}
	if !found {
		t.Fatal("add is not registered as converging")
	}
	if _, err := service.NewFamilies(testFamily()); err != nil {
		t.Fatal(err)
	}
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
	return &service.Request{Caller: service.Caller{Principal: member}, Stdout: &bytes.Buffer{}, Output: wire.OutputJSON, Args: addArgs(t, `{"source":"/x/Probe.tar.gz"}`), InputFile: input, InputKind: wire.FDInFile}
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
	if !slices.Equal(h.counted, []int{-1}) { // its entries are not known: the budget holds the most its size allows
		t.Fatalf("an archive file was held at %v entries", h.counted)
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
	_, _ = handler.Handle(t.Context(), archiveCall(t, 1<<20)) // appstore turns the ErrNoRoom of an archive file into a refusal of its own
	if len(h.store.growErrs) != 1 || !errors.Is(h.store.growErrs[0], ports.ErrNoRoom) {
		t.Fatalf("got %v", h.store.growErrs)
	}
}

// folderCall is an add of an app folder whose tar is size bytes.
func folderCall(t *testing.T, size int64) (*service.Request, *bytes.Buffer) {
	t.Helper()
	c := archiveCall(t, size)
	out := &bytes.Buffer{}
	c.InputKind, c.Args, c.Stdout = wire.FDInDir, addArgs(t, `{"source":"/x/Probe.app"}`), out
	return c, out
}

// A folder is held at what staging itself takes until its entries are counted, then at its count. A device build converted
// afterwards asks for more bytes, and the hold must not fall back to the most its size allows.
func TestAFolderIsHeldAtItsOwnEntries(t *testing.T) {
	h := &addHarness{store: &fakeStore{entries: 300, grows: []int64{6 << 20}}}
	c, _ := folderCall(t, 4<<20)
	if _, err := h.handler().Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if want := []int{stageEntries, 300 + stageEntries, 300 + stageEntries}; !slices.Equal(h.counted, want) {
		t.Fatalf("held at %v entries, want %v", h.counted, want)
	}
	if want := []int64{4 << 20, 4 << 20, (4<<20 + 6<<20 + 1) / 2}; !slices.Equal(h.reserved, want) || h.held != 0 {
		t.Fatalf("held at %v bytes, want %v; %d holds left", h.reserved, want, h.held)
	}
}

// A folder whose count does not fit is refused as one that never got room: what holds the room, and what to do, from `add` and
// from the launch that sends the folder.
func TestAFolderThatDoesNotFitIsRefusedWithWhatHoldsTheRoom(t *testing.T) {
	const said, next = "could not stage app: no room: your account is full", "frostline app list"
	full := &addHarness{store: &fakeStore{entries: 300}, fits: &ports.RoomError{What: "your account is full", Step: nextstep.Frostline("app", "list")}}
	c, out := folderCall(t, 4<<20)
	reply, err := full.handler().Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	if o := decode(t, out.String()); reply.Code == 0 || o["error"] != "stage" || o["message"] != said || o["next"] != next {
		t.Fatalf("add: code %d, %v", reply.Code, o)
	}
	c, _ = folderCall(t, 4<<20)
	filed, failed := full.handler().installUpload(t.Context(), c, ports.RunAs{}, &fake.Runtime{}, &ports.BootSpec{}, "/x/Probe.app", "", startsUp)
	if filed != nil || failed == nil || failed.Message != said || failed.Said().Next != next {
		t.Fatalf("up: %+v, %+v", filed, failed)
	}
	if full.store.plan != nil || full.held != 0 {
		t.Fatalf("a refused folder was installed (%v) or kept its room (%d)", full.store.plan, full.held)
	}
}

// On a disk that is too full the runtime clears old records and says what else can go, or that nothing can, and `add` and the launch
// that sends the folder answer with its words. When it cannot say, for a room that is an admin's to make and for a caller on
// another machine the budget's own step stands; on another refusal the runtime is not asked.
func TestAFullDiskIsToldWithWhatCanGo(t *testing.T) {
	const why, free = "Nothing of Frostline's can go without a loss: the rest of the disk is yours.", "free 3.0 GB, then type the same line again"
	list, apps := nextstep.Frostline("gc"), nextstep.Frostline("app", "list")
	for name, tc := range map[string]struct {
		err       error
		out       ports.WayOut
		why, next string // next: the command, or the words where there is none
		full      ports.RoomError
		asked     int
	}{
		"the runtime says":         {nil, ports.WayOut{Why: why, Hint: free}, why, free, ports.RoomError{What: "short", Step: list, Free: 8, Want: 11}, 1},
		"the runtime cannot say":   {errors.New("no runtime"), ports.WayOut{}, "", "frostline gc", ports.RoomError{What: "short", Step: list, Free: 8, Want: 11}, 1},
		"a share that is full":     {nil, ports.WayOut{Why: why, Hint: free}, "", "frostline app list", ports.RoomError{What: "short", Step: apps}, 0},
		"an answer without a step": {nil, ports.WayOut{Why: why}, "", "frostline gc", ports.RoomError{What: "short", Step: list, Free: 8, Want: 11}, 1},
		"an admin's room":          {nil, ports.WayOut{Why: why, Hint: free}, "", "frostline app list", ports.RoomError{What: "short", Step: apps, Free: 8, Want: 11, Admin: true}, 1},
		"cleared, and still full":  {nil, ports.WayOut{Cleared: "2 old records (0.5 GB)", Why: why, Hint: free}, "Cleared already: 2 old records (0.5 GB). " + why, free, ports.RoomError{What: "short", Step: list, Free: 8, Want: 11}, 2},
	} {
		asked := 0
		handler := func() *Add {
			asked = 0
			h := (&addHarness{store: &fakeStore{entries: 300}, fits: &tc.full}).handler()
			h.State = &fake.Runtime{WayOutFn: func(_ ports.RunAs, free, want uint64) (ports.WayOut, error) {
				if asked++; free != 8 || want != 11 {
					t.Errorf("%s: asked for %d of %d", name, want, free)
				}
				return tc.out, tc.err
			}}
			return h
		}
		c, out := folderCall(t, 1<<20)
		reply, err := handler().Handle(t.Context(), c)
		if err != nil {
			t.Fatal(err)
		}
		o := decode(t, out.String())
		if said, _ := o["why"].(string); reply.Code == 0 || o["message"] != "could not stage app: no room: short" || said != tc.why || cmp.Or(str(o, "next"), str(o, "hint")) != tc.next || asked != tc.asked {
			t.Errorf("%s: add: code %d, asked %d, %v", name, reply.Code, asked, o)
		}
		c.Origin = wire.OriginServe // from another machine
		out.Reset()
		if _, err = handler().Handle(t.Context(), c); err != nil || asked != tc.asked || decode(t, out.String())["next"] != tc.full.Step.Said("").Next {
			t.Errorf("%s: from another machine: asked %d, %v %s", name, asked, err, out)
		}
		c, _ = folderCall(t, 1<<20)
		_, failed := handler().installUpload(t.Context(), c, ports.RunAs{}, &fake.Runtime{}, &ports.BootSpec{}, "/x/Probe.app", "", startsUp)
		if failed == nil || failed.Text("why") != tc.why || cmp.Or(failed.Said().Next, failed.Said().Hint) != tc.next || asked != tc.asked {
			t.Errorf("%s: up: asked %d, %+v", name, asked, failed)
		}
	}
}

// A disk that has its room once old records went: the app is in, and the answer says what went.
func TestAnAppGetsTheRoomOfOldRecords(t *testing.T) {
	const went = "2 old records (0.5 GB)"
	for _, first := range []bool{true, false} { // the room before the copy, or the room for a folder's entries
		asked, held := 0, map[uint64]bool{}
		h := (&addHarness{store: &fakeStore{entries: 300}}).handler()
		full := &ports.RoomError{What: "short", Step: nextstep.Frostline("gc"), Free: 8, Want: 11}
		h.State = &fake.Runtime{WayOutFn: func(ports.RunAs, uint64, uint64) (ports.WayOut, error) {
			asked++
			return ports.WayOut{Cleared: went}, nil
		}}
		h.Budget.Reserve = func(context.Context, string, uint32, int64, int) (uint64, error) {
			if first && asked == 0 {
				return 0, full
			}
			held[7] = true
			return 7, nil
		}
		h.Budget.Fit = func(context.Context, string, uint64, int64, int) error {
			if asked == 0 {
				return full
			}
			return nil
		}
		h.Budget.Release = func(hold uint64) { delete(held, hold) }
		c, out := folderCall(t, 1<<20)
		var told bytes.Buffer
		c.Stderr = &told
		reply, err := h.Handle(t.Context(), c)
		if err != nil || reply.Code != 0 || decode(t, out.String())["cleared"] != went {
			t.Fatalf("add (%v): code %d, %v %s", first, reply.Code, err, out)
		}
		if !strings.Contains(told.String(), "the disk was too full, so this went first: "+went) || asked != 1 || len(held) != 0 {
			t.Errorf("add (%v): asked %d, still held %v, told %q", first, asked, held, told.String())
		}
		asked = 0
		c, _ = folderCall(t, 1<<20)
		filed, failed := h.installUpload(t.Context(), c, ports.RunAs{}, &fake.Runtime{}, &ports.BootSpec{}, "/x/Probe.app", "", startsUp)
		if failed != nil || filed.Cleared != went || asked != 1 || len(held) != 0 {
			t.Errorf("up (%v): %+v, %+v, asked %d, still held %v", first, filed, failed, asked, held)
		}
	}
}

// The runtime checks a launch while the build is taken in. The build that is installed already does not wait for the answer, as the launch makes
// the same check itself; a new one is filed, and room is made for it, only after a yes.
func TestAnUploadIsCheckedWhileItIsTakenIn(t *testing.T) {
	installed := &ports.AppAdded{Name: "Probe", Path: "/state/apps/Probe.app", Build: "b1"}
	answered := make(chan struct{})
	slow := &fake.Runtime{AdmitFn: func(ports.RunAs, *ports.BootSpec) error {
		select {
		case <-answered:
		case <-time.After(20 * time.Second):
			t.Error("a build that is installed waited for the check")
		}
		return nil
	}}
	same := &addHarness{store: &fakeStore{same: map[string]*ports.AppAdded{"Probe": installed}}}
	c, _ := folderCall(t, 4<<20)
	filed, failed := same.handler().installUpload(t.Context(), c, ports.RunAs{}, slow, &ports.BootSpec{}, "/x/Probe.app", "", startsUp)
	close(answered)
	if failed != nil || filed == nil || filed.Path != installed.Path || same.store.plan != nil {
		t.Errorf("the installed build: %+v, %+v, plan %+v", filed, failed, same.store.plan)
	}

	no := &fake.Runtime{AdmitFn: func(ports.RunAs, *ports.BootSpec) error {
		return &ports.StopFailure{Class: "busy", Message: "this device is somebody else's"}
	}}
	for name, h := range map[string]*addHarness{
		"a new build":       {store: &fakeStore{}},
		"a build cut short": {store: &fakeStore{stageErr: errors.New("copy: context canceled")}},
		"a full disk":       {store: &fakeStore{}, fits: &ports.RoomError{What: "short", Step: nextstep.Frostline("gc"), Free: 8, Want: 11}},
	} {
		add := h.handler()
		add.State = &fake.Runtime{WayOutFn: func(ports.RunAs, uint64, uint64) (ports.WayOut, error) {
			t.Errorf("%s: room was made for a launch that is refused", name)
			return ports.WayOut{}, nil
		}}
		c, _ = folderCall(t, 4<<20)
		filed, failed = add.installUpload(t.Context(), c, ports.RunAs{}, no, &ports.BootSpec{}, "/x/Probe.app", "", startsUp)
		if filed != nil || failed == nil || !strings.Contains(failed.Message, "somebody else's") || h.store.plan != nil {
			t.Errorf("%s: %+v, %+v, plan %+v", name, filed, failed, h.store.plan)
		}
	}
}

// A team box takes no `add --shared`: the member is told before anything is reserved or copied.
func TestAMemberOfATeamBoxIsToldToAddTheirOwnApp(t *testing.T) {
	h := &addHarness{store: &fakeStore{noShared: &ports.AppError{Class: "usage", What: "no shared apps here", Step: nextstep.Words("each member adds the app themselves")}}}
	reply, out, _ := h.call(t, member, `{"source":"/x/Probe.app","shared":true}`, wire.OutputJSON)
	o := decode(t, out)
	if hint, _ := o["hint"].(string); reply.Code == 0 || o["error"] != "usage" || !strings.Contains(hint, "each member adds the app themselves") {
		t.Fatalf("code %d, said %s", reply.Code, out)
	}
	if len(h.reserved) != 0 || h.store.staged.Copy != nil || h.store.plan != nil {
		t.Fatalf("reserved %v, plan %+v", h.reserved, h.store.plan)
	}
	if reply, out, _ = h.call(t, member, `{"source":"/x/Probe.app"}`, wire.OutputJSON); reply.Code != 0 {
		t.Fatalf("their own add: code %d, said %s", reply.Code, out)
	}
}

type warmSpecs []ports.WarmSpec

func (w *warmSpecs) WarmApp(_ context.Context, _ ports.RunAs, spec *ports.WarmSpec) (ports.Report, error) {
	*w = append(*w, *spec)
	return ports.Report{}, nil
}

// An app that is filed with the word has a localhost of its own in each launch that filing it brings, also when its build was there already
// and when a launch files it.
func TestTheWordForAnAppsOwnLocalhostGoesWithIt(t *testing.T) {
	yes := true
	kept := map[string]*lifecycle.AppInfo{"Probe|tree:abc": {Name: "Probe", Path: "/state/apps/Probe.app"}}
	for _, own := range []bool{false, true} {
		var warmed warmSpecs
		h := &addHarness{store: &fakeStore{kept: kept}}
		add := h.handler()
		add.Warm = WarmThrough(&warmed)
		for _, raw := range []string{`{"source":"/x/Probe.app","own_localhost":%v}`, `{"source":"/x/Probe.app","source_sig":"tree:abc","own_localhost":%v}`} {
			c, _ := folderCall(t, 1)
			c.Args = addArgs(t, fmt.Sprintf(raw, own))
			if reply, err := add.Handle(t.Context(), c); err != nil || reply.Code != 0 {
				t.Fatalf("exit %d, %v", reply.Code, err)
			}
		}
		spec := ports.BootSpec{}
		if own {
			spec.OwnLocalhost = &yes
		}
		c, _ := folderCall(t, 1)
		if _, failed := add.installUpload(t.Context(), c, ports.RunAs{}, &fake.Runtime{}, &spec, "/x/Probe.app", "", startsUp); failed != nil {
			t.Fatal(failed)
		}
		if len(warmed) != 3 || warmed[0].OwnLocalhost != own || warmed[1].OwnLocalhost != own || warmed[2].OwnLocalhost != own {
			t.Fatalf("asked %v: %+v", own, warmed)
		}
	}
}

// One call says whether the build at hand is the one that is added, by its identity or by its files, and adds nothing.
func TestAddCheckSaysWhetherTheBuildIsTheOneThatIsAdded(t *testing.T) {
	for _, tc := range []struct {
		store *fakeStore
		name  string
		sig   string
		want  string
		next  string
		same  bool
	}{
		{name: "its identity is known", sig: "tree:1", store: &fakeStore{kept: map[string]*lifecycle.AppInfo{"Probe|tree:1": {Name: "Probe"}}}, same: true, want: "Probe is added from this very build"},
		{name: "its files are the same", sig: "tree:2", store: &fakeStore{same: map[string]*ports.AppAdded{"Probe": {Name: "Probe"}}}, same: true, want: "Probe is added from this very build"},
		{name: "another build", sig: "tree:2", store: &fakeStore{existing: map[string]lifecycle.InstalledApp{"Probe": {Stem: "Probe"}}}, want: "another build is added as Probe", next: "frostline app add build/Probe.app"},
		{name: "none", store: &fakeStore{}, want: "no app named Probe is added", next: "frostline app add build/Probe.app"},
	} {
		h := &addHarness{store: tc.store}
		reply, out, _ := h.call(t, admin, `{"source":"build/Probe.app","check":true,"source_sig":"`+tc.sig+`"}`, wire.OutputJSON)
		var got struct {
			Same    *bool  `json:"same"`
			Message string `json:"message"`
			Next    string `json:"next"`
			OK      bool   `json:"ok"`
		}
		if json.Unmarshal([]byte(out), &got) != nil || reply.Err != nil || !got.OK || got.Same == nil || *got.Same != tc.same || got.Message != tc.want || got.Next != tc.next {
			t.Errorf("%s: %s, %+v", tc.name, out, reply.Err)
		}
		if tc.store.filed != "" || tc.store.plan != nil || len(tc.store.marked) != 0 {
			t.Errorf("%s: it was added: %+v", tc.name, tc.store)
		}
	}
}
