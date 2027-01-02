package lifecycleverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"frostline/domain/nextstep"
	"frostline/ports/fake"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// runnerStub is the host's XCTest runner: it records what each phase was asked and answers what the test set.
type runnerStub struct {
	check, list, run, headless, spawn func(t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error)
	// tree answers Tree when set; else the device is up, its prefix prefix
	tree    func(t ports.RunAs, in *ports.TestIn) (ports.Tree, error)
	prefix  model.GuestPath
	targets []ports.RunAs
	words   [][]string
}

func (r *runnerStub) note(t ports.RunAs, in *ports.TestIn) {
	r.targets = append(r.targets, t)
	r.words = append(r.words, slices.Clone(in.Argv))
}

func (r *runnerStub) Check(_ context.Context, t ports.RunAs, in *ports.TestIn) error {
	r.note(t, in)
	if r.check == nil {
		return nil
	}
	_, err := r.check(t, in)
	return err
}

func (r *runnerStub) Tree(_ context.Context, t ports.RunAs, in *ports.TestIn) (ports.Tree, error) {
	r.note(t, in)
	if r.check != nil {
		if _, err := r.check(t, in); err != nil {
			return ports.Tree{}, err
		}
	}
	if r.tree != nil {
		return r.tree(t, in)
	}
	return ports.Tree{Prefix: r.prefix}, nil
}

func (r *runnerStub) List(_ context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	r.note(t, in)
	return r.list(t, in)
}

func (r *runnerStub) Run(_ context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	r.note(t, in)
	return r.run(t, in)
}

func (r *runnerStub) Headless(_ context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	r.note(t, in)
	return r.headless(t, in)
}

func (r *runnerStub) Spawn(_ context.Context, t ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
	r.note(t, in)
	return r.spawn(t, in)
}

// flagValue is the value of --flag=VALUE among words ("" for none).
func flagValue(words []string, flag string) string {
	for _, w := range words {
		if v, ok := strings.CutPrefix(w, flag+"="); ok {
			return v
		}
	}
	return ""
}

// laidOut is an Extract that writes the products of a Debug-iphonesimulator folder: the .xctestrun and one bundle.
func laidOut(t *testing.T, dirs ...string) ports.TreeExtractor {
	t.Helper()
	return func(_ context.Context, copyIn func(io.Writer, int64) (int64, error), _ int64, dst string, _ func(int) error) error {
		if _, err := copyIn(io.Discard, 1<<20); err != nil {
			return err
		}
		if err := os.MkdirAll(dst, 0o700); err != nil {
			return err
		}
		for _, d := range dirs {
			if err := os.MkdirAll(filepath.Join(dst, d), 0o700); err != nil {
				return err
			}
		}
		return os.WriteFile(filepath.Join(dst, "Demo.xctestrun"), []byte("<plist/>"), 0o600)
	}
}

type testStage struct {
	handle *Test
	runner *runnerStub
	root   string
	device string // where a run stages what the devices it starts read
	tree   string // where a call run in the up device's launch tree stages what it reads: io/ beside the device's prefix
}

func newTestStage(t *testing.T) *testStage {
	t.Helper()
	root := t.TempDir()
	state := t.TempDir()
	r := &runnerStub{prefix: model.NewGuestPath(filepath.Join(state, "dn-0123abcd", "p"))}
	device, tree := filepath.Join(state, "device-io"), filepath.Join(state, "dn-0123abcd", "io")
	h := &Test{Runner: r, Extract: laidOut(t), Work: &fake.Workspace{Dir: root, Device: device, Tree: tree}, Sessions: emptySessions{}}
	h.Judge = func() service.Judge { return service.Judge{} }
	return &testStage{root: root, device: device, tree: tree, handle: h, runner: r}
}

func testArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(raw, `"headless"`) { // the xctest action, unless the call names --headless (a grammar of its own)
		raw = `{"action":"xctest",` + strings.TrimPrefix(raw, "{")
		if raw == `{"action":"xctest",}` {
			raw = `{"action":"xctest"}`
		}
	}
	args, err := service.NativeDecoders(&cat)["test"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// artifacts is what a call handed back to its caller.
type artifacts struct {
	files map[string][]byte
	kinds map[string]wire.ArtifactKind
}

func (a *artifacts) send(art wire.Artifact, f *os.File) error {
	body, err := io.ReadAll(f)
	if err != nil {
		return err
	}
	a.files[string(art.Name)] = body
	a.kinds[string(art.Name)] = art.Kind
	return nil
}

func (s *testStage) request(t *testing.T, raw string, got *artifacts) (*service.Request, *strings.Builder, *strings.Builder) {
	t.Helper()
	made, err := os.CreateTemp(t.TempDir(), "products-*.tar")
	if err != nil {
		t.Fatal(err)
	}
	input, err := os.Open(made.Name())
	if err != nil {
		t.Fatal(err)
	}
	_ = made.Close()
	t.Cleanup(func() { _ = input.Close() })
	var out, errOut strings.Builder
	c := &service.Request{
		Caller:    service.Caller{Principal: principal.Principal{Account: "alice", UID: 1002}},
		Output:    wire.OutputJSON,
		Stdout:    &out,
		Stderr:    &errOut,
		Args:      testArgs(t, raw),
		InputFile: input,
		InputKind: wire.FDInDir,
		Device:    "u1002-d1",
		Verb:      "test",
	}
	if got != nil {
		c.Artifact = got.send
	}
	return c, &out, &errOut
}

func newArtifacts() *artifacts {
	return &artifacts{files: map[string][]byte{}, kinds: map[string]wire.ArtifactKind{}}
}

// summaryOf writes the summary the runner publishes beside the junit and log, from the counts and tests a case names.
func summaryOf(t *testing.T, in *ports.TestIn, doc map[string]any) {
	t.Helper()
	dir := flagValue(in.Argv, "--evidence-dir")
	body, err := json.Marshal(doc)
	if err != nil {
		t.Fatal(err)
	}
	for name, data := range map[string][]byte{"summary.json": body, "junit.xml": []byte("<testsuites/>\n"), "test.log": []byte("log\n")} {
		if err := os.WriteFile(filepath.Join(dir, name), data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

func passing() map[string]any {
	return map[string]any{"target": "DemoUITests", "mode": "hosted", "run": 3, "passed": 3, "failed": 0, "skipped": 0, "crashed": 0, "iterations": 1,
		"finished": true, "seconds": 41.5, "skipped_classes": []string{}, "stops": []string{"suite"}, "tests": []map[string]any{}}
}

func messageOf(t *testing.T, out *strings.Builder) string {
	t.Helper()
	msg, _ := answerOf(t, out)["message"].(string)
	return msg
}

func answerOf(t *testing.T, out *strings.Builder) map[string]any {
	t.Helper()
	var obj map[string]any
	if err := json.Unmarshal([]byte(strings.TrimSpace(out.String())), &obj); err != nil {
		t.Fatalf("not one JSON object: %q: %v", out.String(), err)
	}
	return obj
}

func TestTwoRunsOfTheSameSecondHaveNamesOfTheirOwn(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.handle.Now = func() time.Time { return time.Unix(0, 0) }
	var names []string
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		names = append(names, flagValue(in.Argv, "--name"))
		summaryOf(t, in, passing())
		return ports.StopAnswer{"device": json.RawMessage(`"u1002-d1"`)}, nil
	}
	for range 2 {
		c, _, _ := s.request(t, `{"target":"/home/a/Products/Demo.xctestrun","evidence_dir":"/home/a/ev"}`, newArtifacts())
		if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
			t.Fatalf("reply %+v, %v", reply, err)
		}
	}
	if len(names) != 2 || names[0] == names[1] || !testNameRE.MatchString(names[0]) || !strings.HasPrefix(names[0], "test-19700101T000000-") {
		t.Fatalf("names %q", names)
	}
}

func TestAPassingRunAnswersItsCountsAndHandsTheEvidenceOver(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		return ports.StopAnswer{"device": json.RawMessage(`"u1002-d1"`), "same_paths": json.RawMessage(`[]`)}, nil
	}
	got := newArtifacts()
	c, out, _ := s.request(t, `{"target":"/home/a/Products/Demo.xctestrun","name":"first","evidence_dir":"/home/a/ev","junit":"/home/a/junit.xml"}`, got)
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	obj := answerOf(t, out)
	if obj["ok"] != true || obj["run"] != 3.0 || obj["passed"] != 3.0 || obj["target"] != "DemoUITests" || obj["device"] != "u1002-d1" ||
		obj["test_dir"] != "/home/a/ev" || obj["summary"] != "/home/a/ev/summary.json" || obj["junit"] != "/home/a/junit.xml" || obj["cmd"] != "test" {
		t.Fatalf("answer %v", obj)
	}
	if got.kinds["evidence_dir"] != wire.ArtifactDir || string(got.files["junit"]) != "<testsuites/>\n" {
		t.Fatalf("handed over %v", got.kinds)
	}
	tr := tar.NewReader(bytes.NewReader(got.files["evidence_dir"]))
	var names []string
	for {
		head, err := tr.Next()
		if err != nil {
			break
		}
		names = append(names, head.Name)
	}
	slices.Sort(names)
	if !slices.Equal(names, []string{"junit.xml", "summary.json", "test.log"}) {
		t.Fatalf("evidence files %v", names)
	}
	words := s.runner.words[len(s.runner.words)-1]
	for _, w := range words {
		if strings.HasPrefix(w, "--junit") || strings.HasPrefix(w, "--force") || strings.Contains(w, "/home/a/ev") {
			t.Errorf("a word of the caller's own paths reached the runner: %q", w)
		}
	}
	tree := filepath.Dir(flagValue(words, "--xctestrun"))
	if filepath.Base(tree) != "products" || flagValue(words, "--xctestrun") != filepath.Join(tree, "Demo.xctestrun") || flagValue(words, "--path-alias") != "/home/a/Products="+tree ||
		flagValue(words, "--name") != "first" || words[len(words)-1] != filepath.Join(tree, "Demo.xctestrun") {
		t.Fatalf("runner words %v", words)
	}
	for _, dir := range []string{filepath.Dir(tree), filepath.Dir(flagValue(words, "--evidence-dir"))} {
		if _, err := os.Stat(dir); !os.IsNotExist(err) {
			t.Fatalf("the call's folder %s was left behind: %v", dir, err)
		}
	}
}

func TestAFailedRunNamesTheFirstFailureAndExitsOne(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	doc := passing()
	doc["passed"], doc["failed"] = 2, 1
	doc["tests"] = []map[string]any{{"class": "DemoUITests", "name": "testLogin", "result": "failed", "stop": "suite",
		"failed_step": "Tap Login", "failures": []string{"/src/DemoUITests.swift:42: XCTAssertTrue failed"},
		"picture": "failed-DemoUITests.testLogin.png", "elements": "../out.txt"}}
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, doc)
		return ports.StopAnswer{}, nil
	}
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 1 || reply.Err == nil {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	obj := answerOf(t, out)
	if obj["ok"] != false || obj["error"] != "test-failed" || obj["failed"] != 1.0 || obj["failed_test"] != "DemoUITests/testLogin" ||
		obj["message"] != "Tap Login: /src/DemoUITests.swift:42: XCTAssertTrue failed" || obj["evidence"] != "/ev/summary.json" ||
		obj["picture"] != "/ev/failed-DemoUITests.testLogin.png" || obj["elements"] != nil {
		t.Fatalf("answer %v", obj)
	}
	c, out, errOut := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	c.Output = wire.OutputHuman
	if _, err = s.handle.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if shown := out.String() + errOut.String(); !strings.Contains(shown, "  Screen:    /ev/failed-DemoUITests.testLogin.png\n") {
		t.Errorf("a person reads %q", shown)
	}
}

// The runner's remark on the products (a line that the .xctestrun lacked) reaches the caller, whatever the run's end.
func TestTheRunnersNoteIsInTheAnswer(t *testing.T) {
	t.Parallel()
	const note = "the .xctestrun does not load XCTest into the app of DemoTests"
	for name, tc := range map[string]struct {
		note    string
		more    map[string]any
		message string
		code    int
	}{
		"passed":              {note: note},
		"no test ran":         {note: note, more: map[string]any{"run": 0, "passed": 0, "stops": []string{"bound"}}, code: 1, message: "test runner: no tests ran (bound)"},
		"passed, no note":     {},
		"no test ran, silent": {more: map[string]any{"run": 0, "passed": 0, "stops": []string{"bound"}}, code: 1, message: "test runner: no tests ran (bound)"},
	} {
		s := newTestStage(t)
		doc := passing()
		doc["note"] = tc.note
		maps.Copy(doc, tc.more)
		s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			summaryOf(t, in, doc)
			return ports.StopAnswer{}, nil
		}
		c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun"}`, newArtifacts())
		reply, err := s.handle.Handle(t.Context(), c)
		if err != nil || reply.Code != tc.code {
			t.Fatalf("%s: reply %+v, %v", name, reply, err)
		}
		obj := answerOf(t, out)
		said, there := obj["note"]
		if there != (tc.note != "") || there && said != tc.note {
			t.Errorf("%s: note %v", name, said)
		}
		if tc.message != "" && obj["message"] != tc.message {
			t.Errorf("%s: message %v", name, obj["message"])
		}
		c, out, errOut := s.request(t, `{"target":"/p/Demo.xctestrun"}`, newArtifacts())
		c.Output = wire.OutputHuman
		if _, err = s.handle.Handle(t.Context(), c); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if shown := out.String() + errOut.String(); strings.Contains(shown, "  Note: "+note+".\n") != (tc.note != "") {
			t.Errorf("%s: a person reads %q", name, shown)
		}
	}
}

func TestFailureResultIsTheRunnersStageWhenNoCaseFailed(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		step string
		why  string
		sum  testSummary
	}{
		"no test ran":      {step: "test runner", why: "no tests ran (exit)", sum: testSummary{Stops: []string{"exit"}}},
		"suite unfinished": {step: "test runner", why: "suite did not finish (bound)", sum: testSummary{Run: 2, Passed: 2, Stops: []string{"bound"}}},
		"skipped class":    {step: "SetUpDies", why: "test class stopped outside a test case", sum: testSummary{Run: 1, SkippedClasses: []string{"SetUpDies"}}},
		"never started": {step: "A/b", why: "selected test did not start (suite)", sum: testSummary{Run: 1, Stops: []string{"suite"}, Sessions: &struct {
			NotStarted []string `json:"not_started"`
		}{[]string{"A/b"}}}},
		"no iteration":        {step: "test runner", why: "no tests ran (no iteration)", sum: testSummary{}},
		"a crash with a stop": {step: "C/t", why: "runner stopped (test-hang)", sum: crashedTest()},
	} {
		got := failureResult(&tc.sum, "/ev/summary.json", "/ev/test.log")
		if got["failed_step"] != tc.step || got["failure_text"] != tc.why || got["message"] != tc.step+": "+tc.why {
			t.Errorf("%s: %v", name, got)
		}
	}
}

func TestARefusedDeviceGateStopsBeforeAnythingIsStaged(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.check = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) {
		return nil, stepErr("permission", "device u1002-d1 is not yours: test needs its owner", map[string]any{"next": "frostline test"})
	}
	s.handle.Extract = func(context.Context, func(io.Writer, int64) (int64, error), int64, string, func(int) error) error {
		t.Error("the products were staged for a call the device gate refused")
		return nil
	}
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun"}`, nil)
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 2 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	if obj := answerOf(t, out); obj["error"] != "permission" || obj["cmd"] != "test" {
		t.Fatalf("answer %v", obj)
	}
	if len(s.runner.words) != 1 {
		t.Fatalf("the runner was asked %d times", len(s.runner.words))
	}
}

func TestUsageRefusalsAreAnsweredBeforeTheDeviceIsAsked(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct{ raw, message string }{
		"a name with a slash":    {`{"target":"/p","name":"a/b"}`, "name must match"},
		"keychain without clear": {`{"target":"/p","keychain":true}`, "go with --clear-state"},
		"keep keychain":          {`{"target":"/p","keep_keychain":true}`, "go with --clear-state"},
	} {
		s := newTestStage(t)
		c, out, _ := s.request(t, tc.raw, nil)
		reply, err := s.handle.Handle(t.Context(), c)
		if err != nil || reply.Code != 2 || len(s.runner.words) != 0 {
			t.Errorf("%s: reply %+v, %v, asked %d", name, reply, err, len(s.runner.words))
			continue
		}
		if obj := answerOf(t, out); obj["error"] != "usage" || !strings.Contains(messageOf(t, out), tc.message) {
			t.Errorf("%s: %v", name, obj)
		}
	}
}

func TestThePackedProductsFindTheirXctestrunOrSayHowToName(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.handle.Extract = func(_ context.Context, _ func(io.Writer, int64) (int64, error), _ int64, dst string, _ func(int) error) error {
		must := func(err error) {
			if err != nil {
				t.Fatal(err)
			}
		}
		must(os.MkdirAll(dst, 0o700))
		must(os.WriteFile(filepath.Join(dst, "A.xctestrun"), nil, 0o600))
		must(os.WriteFile(filepath.Join(dst, "B.xctestrun"), nil, 0o600))
		return os.WriteFile(filepath.Join(dst, "._A.xctestrun"), nil, 0o600)
	}
	c, out, _ := s.request(t, `{"target":"/p"}`, nil)
	if reply, _ := s.handle.Handle(t.Context(), c); reply.Code != 2 {
		t.Fatalf("two .xctestrun files were not refused: %+v", reply)
	}
	if msg := messageOf(t, out); !strings.Contains(msg, "pass --xctestrun FILE (found 2 .xctestrun files next to /p)") {
		t.Fatalf("message %q", msg)
	}
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		return ports.StopAnswer{}, nil
	}
	c, _, _ = s.request(t, `{"target":"/p","xctestrun":"/p/B.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	if reply, _ := s.handle.Handle(t.Context(), c); reply.Code != 0 {
		t.Fatalf("the named .xctestrun was refused: %+v", reply)
	}
	if got := filepath.Base(flagValue(s.runner.words[len(s.runner.words)-1], "--xctestrun")); got != "B.xctestrun" {
		t.Fatalf("ran %s", got)
	}
	c, out, _ = s.request(t, `{"target":"/p","xctestrun":"/elsewhere/B.xctestrun","evidence_dir":"/ev"}`, nil)
	if reply, _ := s.handle.Handle(t.Context(), c); reply.Code != 2 || !strings.Contains(messageOf(t, out), "must be inside the test products folder /p") {
		t.Fatalf("an .xctestrun outside the products was not refused: %s", out.String())
	}
}

func TestAProductsTargetBesideItsArchiveRootIsResolved(t *testing.T) {
	t.Parallel()
	tree := t.TempDir()
	if err := os.MkdirAll(filepath.Join(tree, "Demo.xctest"), 0o700); err != nil {
		t.Fatal(err)
	}
	if got := resolveProducts(tree, "/b/Debug-iphonesimulator/Demo.xctest"); got.base != "/b/Debug-iphonesimulator" || got.target != filepath.Join(tree, "Demo.xctest") {
		t.Fatalf("a bundle beside its archive root: %+v", got)
	}
	if got := resolveProducts(tree, "/b/Products"); got.base != "/b/Products" || got.target != tree {
		t.Fatalf("the products folder itself: %+v", got)
	}
}

// liveSessions is the stored records of the devices named, each with a supervisor the judge says runs, and that judge.
func liveSessions(t *testing.T, names ...string) (map[string]json.RawMessage, service.Judge) {
	t.Helper()
	rows, live := map[string]json.RawMessage{}, map[int]bool{}
	for i, name := range names {
		pid, id := 100+i, "s-"+name
		live[pid] = true
		rows[name] = json.RawMessage(`{"id":"` + id + `","state":"ready","supervisor_pid":` + strconv.Itoa(pid) + `,"supervisor_t":1,"t_up":1}`)
	}
	return rows, service.Judge{Runs: func(pid int, _ uint64) bool { return live[pid] }, Now: time.Unix(1000, 0)}
}

func TestAHostedRunTakesADeviceOfItsOwnOnlyWhenAnotherSessionIsLive(t *testing.T) {
	t.Parallel()
	every := make([]string, 0, testDeviceMax)
	for n := 1; n <= testDeviceMax; n++ {
		every = append(every, "t"+strconv.Itoa(n))
	}
	for name, tc := range map[string]struct {
		want string
		live []string
		busy bool
	}{
		"nothing is live":           {want: "", live: nil},
		"the solo session is live":  {want: "t1", live: []string{"@solo"}},
		"t1 is live":                {want: "t2", live: []string{"@solo", "t1"}},
		"a gap is taken":            {want: "t2", live: []string{"t1", "t3"}},
		"every test device is live": {want: "", live: every, busy: true},
	} {
		s := newTestStage(t)
		rows, judge := liveSessions(t, tc.live...)
		rows["d9"] = json.RawMessage(`{"id":"gone","state":"ended"}`)
		s.handle.Judge = func() service.Judge { return judge }
		s.handle.Reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) { return rows, nil }
		got, failed := s.handle.pickDevice(t.Context())
		if tc.busy != (failed != nil && failed.Class == "busy") || got != tc.want {
			t.Errorf("%s: %q %v, want %q busy=%t", name, got, failed, tc.want, tc.busy)
		}
		if failed != nil && !strings.Contains(failed.Message, "All 16 test devices are in use by other test runs") {
			t.Errorf("%s: %q", name, failed.Message)
		}
	}
}

func TestAPlainTestOnTheSoloBoxRunsOnTheDeviceItWasPicked(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	rows, judge := liveSessions(t, "@solo")
	s.handle.Judge = func() service.Judge { return judge }
	s.handle.Reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) { return rows, nil }
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		return ports.StopAnswer{}, nil
	}
	c, _, _ := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	c.Device, c.Principal = "", principal.Principal{}
	if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	if got := s.runner.targets[len(s.runner.targets)-1].Device; got != "t1" {
		t.Fatalf("ran on %q", got)
	}
	// a member's own default device is never replaced
	c, _, _ = s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	if _, err := s.handle.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if got := s.runner.targets[len(s.runner.targets)-1].Device; got != "u1002-d1" {
		t.Fatalf("a member's device became %q", got)
	}
}

func TestTheStepsWordsDropTheCallersPathsAndKeepTheRest(t *testing.T) {
	t.Parallel()
	argv := []string{"--force", "--keep-products", "--junit=/o.xml", "--evidence-dir=/ev", "--xctestrun=/x", "--same-path=/s=/g", "--path-alias=/a=/b", "--name=n",
		"--minutes=5", "/products"}
	drop := []string{"--evidence-dir", "--junit", "--xctestrun", "--same-path", "--path-alias", "--name"}
	if got := words(argv, drop, false, "/products"); !slices.Equal(got, []string{"--keep-products", "--minutes=5"}) {
		t.Fatalf("without clear-state: %v", got)
	}
	if got := words(argv, drop, true, "/products"); !slices.Equal(got, []string{"--force", "--keep-products", "--minutes=5"}) {
		t.Fatalf("with clear-state: %v", got)
	}
	if positional([]string{"--minutes=5", "/products"}) != "/products" || positional([]string{"--list"}) != "" {
		t.Fatal("the positional is the one word that is not an option")
	}
}

func TestAListAnswersTheRunnersListWithoutADevice(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.list = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		if !slices.Contains(in.Argv, "--list") || flagValue(in.Argv, "--name") != "" {
			t.Errorf("list words %v", in.Argv)
		}
		return ports.StopAnswer{"ok": json.RawMessage(`true`), "target": json.RawMessage(`"Demo"`), "ui": json.RawMessage(`false`),
			"bundle": json.RawMessage(`"/b/Demo.xctest"`), "count": json.RawMessage(`4`)}, nil
	}
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","list":true}`, nil)
	c.Device = ""
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	if obj := answerOf(t, out); obj["count"] != 4.0 || obj["target"] != "Demo" || obj["cmd"] != "test" {
		t.Fatalf("answer %v", obj)
	}
	var human strings.Builder
	c, _, _ = s.request(t, `{"target":"/p/Demo.xctestrun","list":true}`, nil)
	c.Output, c.Stdout = wire.OutputHuman, &human
	if _, err := s.handle.Handle(t.Context(), c); err != nil || !strings.HasSuffix(strings.TrimSpace(human.String()), "test · target Demo, ui False, bundle /b/Demo.xctest, count 4") {
		t.Fatalf("human text %q, %v", human.String(), err)
	}
}

func TestALaunchThatFailedHandsOverWhatWasPublishedAndNamesTheCallersCopy(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		return nil, stepErr("launch-failed", "the test launch stopped before the runner started: boom", map[string]any{
			"test_dir": "/var/lib/frostline/runs/x.test", "evidence": "/var/lib/frostline/runs/x.test/test.log", "why": "launch-blocked", "next": "frostline logs --run x --launcher"})
	}
	got := newArtifacts()
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","name":"x","evidence_dir":"/home/a/ev"}`, got)
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 8 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	obj := answerOf(t, out)
	if obj["error"] != "launch-failed" || obj["test_dir"] != "/home/a/ev" || obj["evidence"] != "/home/a/ev/test.log" || obj["next"] != "frostline --device u1002-d1 logs --run x --launcher" {
		t.Fatalf("answer %v", obj)
	}
	if got.kinds["evidence_dir"] != wire.ArtifactDir {
		t.Fatalf("the evidence was not handed over: %v", got.kinds)
	}
}

func TestAMissingSummaryIsAnInternalFailureNotAPass(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.run = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) { return ports.StopAnswer{}, nil }
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 22 || answerOf(t, out)["error"] != "internal" {
		t.Fatalf("reply %+v, %v, %s", reply, err, out.String())
	}
}

func TestHeadlessPassesTheRunnersWordsAndExitThrough(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.headless = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		if err := os.WriteFile(flagValue(in.Argv, "--junit"), []byte("<testsuites/>"), 0o600); err != nil {
			t.Error(err)
		}
		saidInStage(t, s, in, "Test Case 'A.b' failed\n", "frostline exec: 1 test failed\n")
		return ports.StopAnswer{"exit": json.RawMessage(`1`)}, nil
	}
	got := newArtifacts()
	c, out, errOut := s.request(t, `{"headless":true,"target":"/p/Demo.xctest","junit":"/home/a/j.xml","only":["A/b"],"up":"settings"}`, got)
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 1 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	if out.String() != "Test Case 'A.b' failed\n" || errOut.String() != "frostline exec: 1 test failed\n" || string(got.files["junit"]) != "<testsuites/>" {
		t.Fatalf("stdout %q stderr %q junit %q", out.String(), errOut.String(), got.files["junit"])
	}
	words := s.runner.words[len(s.runner.words)-1]
	if !slices.Contains(words, "--headless") || !slices.Contains(words, "--only=A/b") || !slices.Contains(words, "--up=settings") || flagValue(words, "--staged") == "" ||
		strings.Contains(strings.Join(words, " "), "/home/a") {
		t.Fatalf("headless words %v", words)
	}
	for _, w := range words {
		if strings.HasPrefix(w, "--evidence-dir") {
			t.Errorf("a stray %s reached the headless runner", w)
		}
	}
}

func TestTheStepsAreTheCoresOwnAndTestSharesItsDevice(t *testing.T) {
	t.Parallel()
	if !authz.InternalStep("_test-step") || authz.InternalStep("test") {
		t.Error("InternalStep must name the test step, and not the verb")
	}
	n := (&Test{}).Native()
	if !n.Concurrent || n.Name != "test" {
		t.Errorf("native %+v", n)
	}
}

func TestAnArgumentOfAnotherKindIsAUsageError(t *testing.T) {
	t.Parallel()
	h := &Test{}
	_, err := h.Handle(t.Context(), &service.Request{Args: upArgs(t)})
	var wireErr *service.Failure
	if !errors.As(err, &wireErr) || wireErr.Code != wire.CodeUsage {
		t.Fatalf("err %v", err)
	}
}

func TestAProductsPathThatIsNotAbsoluteAndCleanIsRefusedBeforeAnythingIsStaged(t *testing.T) {
	t.Parallel()
	for _, target := range []string{"/x/..", "/a/./b", "/", "/a=b"} {
		s := newTestStage(t)
		c, out, _ := s.request(t, `{"target":"`+target+`","evidence_dir":"/ev"}`, nil)
		reply, err := s.handle.Handle(t.Context(), c)
		if err != nil || reply.Code != 2 || answerOf(t, out)["error"] != "usage" {
			t.Errorf("%s: reply %+v, %v, %s", target, reply, err, out.String())
		}
	}
}

func TestTheStagingRoomIsReservedPerAccountAndAnEmptyRoomRefuses(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	var held, freed []uint64
	s.handle.Budget = Budget{
		Reserve: func(_ context.Context, account string, uid uint32, _ int64, _ int) (uint64, error) {
			if account != "alice" || uid != 1002 {
				t.Errorf("reserved for %q %d", account, uid)
			}
			if len(held) == 1 {
				return 0, errors.New("no room for another call")
			}
			held = append(held, 7)
			return 7, nil
		},
		Release: func(h uint64) { freed = append(freed, h) },
	}
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		if len(freed) != 0 {
			t.Errorf("the staging room was given back while the run still used the copies: %v", freed)
		}
		summaryOf(t, in, passing())
		return ports.StopAnswer{}, nil
	}
	c, _, _ := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
	if reply, _ := s.handle.Handle(t.Context(), c); reply.Code != 0 || !slices.Equal(freed, []uint64{7}) {
		t.Fatalf("reply %+v, freed %v", reply, freed)
	}
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, nil)
	if reply, _ := s.handle.Handle(t.Context(), c); reply.Code != 125 || !strings.Contains(messageOf(t, out), "no room for another call") {
		t.Fatalf("a call with no room was staged: %s", out.String())
	}
}

func TestAHeadlessCallersOwnStagedWordNeverReachesTheRunner(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.headless = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		saidInStage(t, s, in, "", "")
		return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
	}
	c, _, _ := s.request(t, `{"headless":true,"target":"/p/Demo.xctest","staged":"/"}`, nil)
	if _, err := s.handle.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	words := s.runner.words[len(s.runner.words)-1]
	var staged []string
	for _, w := range words {
		if strings.HasPrefix(w, "--staged=") {
			staged = append(staged, w)
		}
	}
	if len(staged) != 1 || staged[0] == "--staged=/" {
		t.Fatalf("staged words %v", staged)
	}
}

// saidInStage is the runner leaving what a headless run printed where it was told to, after checking that everything the
// guarded worker reads or writes lies below the stage root the device's tree can see, and nothing below the hidden one.
func saidInStage(t *testing.T, s *testStage, in *ports.TestIn, stdout, stderr string) {
	t.Helper()
	dir := flagValue(in.Argv, "--said-dir")
	paths := []string{dir, flagValue(in.Argv, "--staged"), in.Argv[len(in.Argv)-1]}
	if junit := flagValue(in.Argv, "--junit"); junit != "" {
		paths = append(paths, junit)
	}
	for _, p := range paths {
		if !strings.HasPrefix(p, s.tree+"/") || strings.Contains(strings.Join(in.Argv, " "), s.root+"/") {
			t.Errorf("a headless path outside the visible stage root: %q in %v", p, in.Argv)
		}
	}
	for name, text := range map[string]string{"headless.stdout": stdout, "headless.stderr": stderr} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

func TestAHeadlessRunThatLeftNoOutputIsAnInternalFailureNotAPass(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.headless = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) {
		return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
	}
	c, out, _ := s.request(t, `{"headless":true,"target":"/p/Demo.xctest"}`, nil)
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 22 || answerOf(t, out)["error"] != "internal" {
		t.Fatalf("reply %+v, %v, %s", reply, err, out.String())
	}
}

// Every archive's own entries count against the room, as they add up: many --same-path trees are held by their sum, and the
// one that no longer fits is refused with what is using the room and the command that frees it, before it is written.
func TestEverySamePathTreeIsHeldByItsOwnEntriesAndARefusalSaysHowToFreeRoom(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	var asked []int
	var wrote []string
	s.handle.Budget = Budget{
		Reserve: func(context.Context, string, uint32, int64, int) (uint64, error) { return 7, nil },
		Fit: func(_ context.Context, account string, hold uint64, _ int64, entries int) error {
			if account != "alice" || hold != 7 {
				t.Errorf("fit for %q %d", account, hold)
			}
			asked = append(asked, entries)
			if entries > 100_000 {
				return &ports.RoomError{What: "your account would hold more than its files and folders", Step: nextstep.Frostline("app", "list")}
			}
			return nil
		},
		Release: func(uint64) {},
	}
	products := laidOut(t)
	s.handle.Extract = func(ctx context.Context, copyIn func(io.Writer, int64) (int64, error), limit int64, dst string, admit func(int) error) error {
		if err := admit(40_000); err != nil {
			return err
		}
		wrote = append(wrote, filepath.Base(dst))
		return products(ctx, copyIn, limit, dst, nil)
	}
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","same_path":["/a","/b","/c"],"evidence_dir":"/ev"}`, nil)
	for range 3 {
		c.Inputs = append(c.Inputs, service.Input{File: c.InputFile})
	}
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 125 {
		t.Fatalf("reply %+v, %v, %s", reply, err, out.String())
	}
	one := 40_000 + archiveEntries
	if !slices.Equal(asked, []int{callEntries + one, callEntries + 2*one, callEntries + 3*one}) || !slices.Equal(wrote, []string{"products", "same-0"}) {
		t.Fatalf("asked %v, wrote %v", asked, wrote)
	}
	obj := answerOf(t, out)
	if obj["next"] != "frostline app list" || !strings.Contains(messageOf(t, out), "could not stage /b: no room: your account would hold more than its files and folders") {
		t.Fatalf("answer %v", obj)
	}
}

// The summary of a headless run is the runner's last stderr line. `--json` is also the command's own output flag, so the
// runner never saw it (since #1828): the output mode asks for it. What the run prints names the caller's folders, not the
// service's copies.
func TestAHeadlessRunInJSONModeAsksForTheSummaryAndNamesTheCallersPaths(t *testing.T) {
	t.Parallel()
	for _, mode := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
		s := newTestStage(t)
		s.handle.Extract = laidOut(t, "Demo.xctest") // the front sends the folder beside the bundle it was given
		s.runner.headless = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			said := `{"mode":"headless","bundle":"` + flagValue(in.Argv, "--staged") + `/Demo.xctest","junit":"` + flagValue(in.Argv, "--junit") + `"}` + "\n"
			saidInStage(t, s, in, "", said)
			if err := os.WriteFile(flagValue(in.Argv, "--junit"), []byte("<testsuites/>"), 0o600); err != nil {
				t.Error(err)
			}
			return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
		}
		c, _, errOut := s.request(t, `{"headless":true,"target":"/p/Demo.xctest","junit":"/home/a/j.xml"}`, newArtifacts())
		c.Output = mode
		if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
			t.Fatalf("reply %+v, %v", reply, err)
		}
		words := s.runner.words[len(s.runner.words)-1]
		if got := slices.Contains(words, "--json"); got != (mode == wire.OutputJSON) || words[len(words)-1] != flagValue(words, "--staged")+"/Demo.xctest" {
			t.Errorf("%s: words %v", mode, words)
		}
		if errOut.String() != `{"mode":"headless","bundle":"/p/Demo.xctest","junit":"/home/a/j.xml"}`+"\n" {
			t.Errorf("%s: the caller read %q", mode, errOut.String())
		}
	}
}

func crashedTest() testSummary {
	sum := testSummary{Run: 1, Crashed: 1, Stops: []string{"test-hang"}}
	sum.Tests = append(sum.Tests, struct {
		Class      string   `json:"class"`
		Name       string   `json:"name"`
		Result     string   `json:"result"`
		Stop       string   `json:"stop"`
		FailedStep string   `json:"failed_step"`
		Picture    string   `json:"picture"`
		Elements   string   `json:"elements"`
		Failures   []string `json:"failures"`
	}{Class: "C", Name: "t", Result: "crashed", Stop: "test-hang"})
	return sum
}

// treeOf is the stage's products copy a runner words name (--xctestrun=TREE/FILE).
func treeOf(t *testing.T, argv []string) string {
	t.Helper()
	run := flagValue(argv, "--xctestrun")
	if run == "" {
		t.Fatalf("no --xctestrun in %v", argv)
	}
	return filepath.Dir(run)
}

func TestTheAnswerNamesTheCallersFoldersNotTheServices(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.runner.list = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		tree := treeOf(t, in.Argv)
		return ports.StopAnswer{"ok": json.RawMessage(`true`), "bundle": mustRaw(tree + "/Demo.xctest"), "count": json.RawMessage(`1`)}, nil
	}
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","list":true}`, nil)
	if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	if obj := answerOf(t, out); obj["bundle"] != "/p/Demo.xctest" {
		t.Fatalf("the list named the service's folder: %v", obj)
	}
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		tree := treeOf(t, in.Argv)
		return ports.StopAnswer{"device": json.RawMessage(`"u1002-d1"`), "same_paths": mustRaw([]string{tree + "=/p", tree + "=" + tree})}, nil
	}
	c, out, _ = s.request(t, `{"target":"/p/Demo.xctestrun","name":"n1","evidence_dir":"/ev"}`, newArtifacts())
	if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	if obj := answerOf(t, out); !slices.Equal(anyStrings(obj["same_paths"]), []string{"/p=/p", "/p=/p"}) {
		t.Fatalf("the answer named the service's folder: %v", obj["same_paths"])
	}
}

// The namespace guard of a launch tree hides the core's private root, so a hosted run's products and --same-path folders are
// staged where the device can read them, and only the evidence stays private.
func TestAHostedRunStagesWhatTheDeviceReadsOutsideThePrivateRoot(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	var words []string
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		words = in.Argv
		summaryOf(t, in, passing())
		return ports.StopAnswer{"device": json.RawMessage(`"u1002-d1"`)}, nil
	}
	c, _, _ := s.request(t, `{"target":"/p/Demo.xctestrun","same_path":["/home/a/src","/home/a/data=/guest/data"],"evidence_dir":"/ev"}`, newArtifacts())
	c.Inputs = sameInputs(t, 2)
	if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	var shown []string
	for _, w := range words {
		for _, flag := range []string{"--xctestrun=", "--path-alias=", "--same-path="} {
			if v, ok := strings.CutPrefix(w, flag); ok {
				if flag == "--path-alias=" {
					_, v, _ = strings.Cut(v, "=")
				}
				shown = append(shown, v)
			}
		}
	}
	if len(shown) != 4 {
		t.Fatalf("runner words %v", words)
	}
	for _, path := range shown {
		if !strings.HasPrefix(path, s.device+"/") {
			t.Errorf("the device cannot read %q: it is not under %s", path, s.device)
		}
	}
	if evidence := flagValue(words, "--evidence-dir"); !strings.HasPrefix(evidence, s.root+"/") {
		t.Errorf("the evidence left the private root: %q", evidence)
	}
	for _, root := range []string{s.root, s.device} {
		if left, err := os.ReadDir(root); err != nil || len(left) != 0 {
			t.Errorf("left behind in %s: %v %v", root, left, err)
		}
	}
}

// sameInputs is the archives of n --same-path folders, after the products'.
func sameInputs(t *testing.T, n int) []service.Input {
	t.Helper()
	out := make([]service.Input, 0, n)
	for i := range n {
		path := filepath.Join(t.TempDir(), "same-"+strconv.Itoa(i)+".tar")
		if err := os.WriteFile(path, nil, 0o600); err != nil {
			t.Fatal(err)
		}
		f, err := os.Open(path) //nolint:gosec // a file this test made
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = f.Close() })
		out = append(out, service.Input{File: f})
	}
	return out
}

// tarFiles is the files of an archive and what each holds.
func tarFiles(t *testing.T, body []byte) map[string]string {
	t.Helper()
	tr := tar.NewReader(bytes.NewReader(body))
	out := map[string]string{}
	for {
		head, err := tr.Next()
		if errors.Is(err, io.EOF) {
			return out
		}
		if err != nil {
			t.Fatal(err)
		}
		data, err := io.ReadAll(tr)
		if err != nil {
			t.Fatal(err)
		}
		out[head.Name] = string(data)
	}
}

// --same-path-rw: the core's copies are stamped before the run, what the workspace says the run wrote in them goes back with
// the evidence, and the answer names it by the caller's own path. A failing run hands it back too.
func TestWhatATestWroteInItsSamePathsComesBackWithTheEvidence(t *testing.T) {
	t.Parallel()
	for name, failing := range map[string]bool{"passed": false, "failed": true} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			s := newTestStage(t)
			work := &fake.Workspace{Dir: s.root, Device: s.device, Tree: s.tree, LeftOut: []string{`"0/big": over`}}
			s.handle.Work = work
			s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
				if !slices.Contains(in.Argv, "--same-path-rw") {
					t.Errorf("the runner was not asked for writable folders: %v", in.Argv)
				}
				var shown []string
				for _, w := range in.Argv {
					if v, ok := strings.CutPrefix(w, "--same-path="); ok {
						dir, _, _ := strings.Cut(v, "=")
						shown = append(shown, dir)
					}
				}
				if len(work.Stamped) != 1 || !slices.Equal(work.Stamped[0], shown) || len(shown) != 2 {
					t.Errorf("stamped %v before showing %v", work.Stamped, shown)
				}
				work.Wrote = map[string]string{"0/out/App/steps.jsonl": "{}\n"}
				doc := passing()
				if failing {
					doc["passed"], doc["failed"] = 2, 1
				}
				summaryOf(t, in, doc)
				return ports.StopAnswer{"device": json.RawMessage(`"u1002-d1"`)}, nil
			}
			got := newArtifacts()
			c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","same_path":["/home/a/par","/home/a/src"],"same_path_rw":true,"evidence_dir":"/home/a/ev"}`, got)
			c.Inputs = sameInputs(t, 2)
			if _, err := s.handle.Handle(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			obj := answerOf(t, out)
			if obj["same_path_written"] != "/home/a/ev/same-path" || obj["test_dir"] != "/home/a/ev" ||
				!slices.Equal(anyStrings(obj["same_path_skipped"]), []string{`"0/big": over`}) {
				t.Fatalf("answer %v", obj)
			}
			if files := tarFiles(t, got.files["evidence_dir"]); len(files) != 4 || files["same-path/0/out/App/steps.jsonl"] != "{}\n" {
				t.Fatalf("handed over %v", files)
			}
		})
	}
}

// A run without --same-path-rw hands back nothing of its --same-path copies, which are never stamped.
func TestWithoutSamePathRwNothingOfASamePathComesBack(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	work := &fake.Workspace{Dir: s.root, Device: s.device, Tree: s.tree, Wrote: map[string]string{"0/new": "x"}}
	s.handle.Work = work
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		return ports.StopAnswer{}, nil
	}
	got := newArtifacts()
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","same_path":["/a"],"evidence_dir":"/ev"}`, got)
	c.Inputs = sameInputs(t, 1)
	if _, err := s.handle.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if files := tarFiles(t, got.files["evidence_dir"]); len(files) != 3 || len(work.Stamped) != 0 || answerOf(t, out)["same_path_written"] != nil {
		t.Fatalf("handed over %v, stamped %v", files, work.Stamped)
	}
}

// A written file that cannot be finished (a process that outlived the run cut it short) costs the written files, not the
// summary, JUnit file and log.
func TestWrittenFilesThatCannotBeReadDoNotLoseTheEvidence(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	s.handle.Work = &fake.Workspace{Dir: s.root, Device: s.device, Tree: s.tree, AddFails: io.ErrUnexpectedEOF}
	s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		summaryOf(t, in, passing())
		return ports.StopAnswer{}, nil
	}
	got := newArtifacts()
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","same_path":["/a"],"same_path_rw":true,"evidence_dir":"/ev"}`, got)
	c.Inputs = sameInputs(t, 1)
	if _, err := s.handle.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	obj := answerOf(t, out)
	skipped := anyStrings(obj["same_path_skipped"])
	if files := tarFiles(t, got.files["evidence_dir"]); len(files) != 3 || obj["summary"] != "/ev/summary.json" || obj["same_path_written"] != nil ||
		len(skipped) != 1 || !strings.Contains(skipped[0], "could not be handed back") {
		t.Fatalf("handed over %v, answer %v", files, obj)
	}
}

func TestSamePathRwWithoutASamePathIsRefusedBeforeAnythingIsStaged(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun","same_path_rw":true}`, nil)
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code == 0 || answerOf(t, out)["error"] != "usage" || messageOf(t, out) != "--same-path-rw goes with --same-path" {
		t.Fatalf("reply %+v %v %v", reply, err, answerOf(t, out))
	}
	if len(s.runner.words) != 0 {
		t.Fatalf("the runner was asked: %v", s.runner.words)
	}
}

// Two tests of one account run side by side: each holds its own staging room from its start to its end, the second is not
// refused for the first's hold, and each gives back exactly its own.
func TestTwoTestsOfOneAccountHoldTheirOwnRoomAtOnce(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	live, peak, next := map[uint64]bool{}, 0, uint64(0)
	budget := Budget{
		Reserve: func(_ context.Context, _ string, uid uint32, _ int64, _ int) (uint64, error) {
			mu.Lock()
			defer mu.Unlock()
			next++
			live[next] = true
			peak = max(peak, len(live))
			return uint64(uid)<<32 | next, nil
		},
		Release: func(h uint64) {
			mu.Lock()
			defer mu.Unlock()
			if !live[h&0xffffffff] {
				t.Errorf("hold %d released twice or never held", h)
			}
			delete(live, h&0xffffffff)
		},
	}
	inRun := make(chan struct{}, 2)
	proceed := make(chan struct{})
	var wg sync.WaitGroup
	replies := make(chan int, 2)
	for range 2 {
		s := newTestStage(t)
		s.handle.Budget = budget
		s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			inRun <- struct{}{}
			<-proceed // both tests are inside their runs, so both holds are live
			summaryOf(t, in, passing())
			return ports.StopAnswer{}, nil
		}
		c, _, _ := s.request(t, `{"target":"/p/Demo.xctestrun","evidence_dir":"/ev"}`, newArtifacts())
		wg.Add(1)
		go func() {
			defer wg.Done()
			reply, _ := s.handle.Handle(t.Context(), c)
			replies <- reply.Code
		}()
	}
	<-inRun
	<-inRun
	mu.Lock()
	if len(live) != 2 {
		t.Errorf("%d holds while two tests run, want 2", len(live))
	}
	mu.Unlock()
	close(proceed)
	wg.Wait()
	close(replies)
	for code := range replies {
		if code != 0 {
			t.Errorf("a test was refused or failed: exit %d", code)
		}
	}
	if len(live) != 0 || peak != 2 {
		t.Fatalf("holds left %d, peak %d", len(live), peak)
	}
}

// A headless run asks which up device it runs on with its own words (its --up) and stages everything in io/ beside that
// device's prefix, where the device's launch tree sees it; the folder goes when the call ends.
func TestAHeadlessRunStagesBesideTheDevicesPrefix(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	var staged string
	s.runner.headless = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		staged = flagValue(in.Argv, "--staged")
		saidInStage(t, s, in, "", "")
		return ports.StopAnswer{"exit": json.RawMessage(`0`)}, nil
	}
	c, _, _ := s.request(t, `{"headless":true,"target":"/p/Demo.xctest","up":"settings"}`, newArtifacts())
	if reply, err := s.handle.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	asked := s.runner.words[0]
	if !slices.Equal(asked, c.Args.Argv()) || !slices.Contains(asked, "--up=settings") {
		t.Fatalf("the device was asked for with %v, not the call's words %v", asked, c.Args.Argv())
	}
	if call, ok := within(s.tree, staged); !ok || strings.Count(call, "/") != 1 {
		t.Fatalf("staged %q, not in one call's folder below %s", staged, s.tree)
	}
	if left, err := os.ReadDir(s.tree); err != nil || len(left) != 0 {
		t.Fatalf("left behind in %s: %v %v", s.tree, left, err)
	}
	if staged := s.handle.Work.(*fake.Workspace).Staged; !slices.Equal(staged, []model.GuestPath{s.runner.prefix}) { //nolint:forcetypeassert // the stage's own fake
		t.Fatalf("staged beside %d prefixes, not the device's", len(staged))
	}
	if _, err := os.Stat(s.device); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a headless run staged in the run's root: %v", err)
	}
}

// With no device to run on, a headless run answers what the runner said and its exit status, as it did when the runner itself
// found no device: nothing is staged and the run is not asked for.
func TestAHeadlessRunWithNoDeviceAnswersWhatTheRunnerSaid(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	said := "frostline test: no device is up: run `frostline up APP` (any app, e.g. settings) first, or pass --up\n"
	s.runner.tree = func(ports.RunAs, *ports.TestIn) (ports.Tree, error) { return ports.Tree{Said: said, Exit: 125}, nil }
	s.runner.headless = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) {
		t.Error("the run was asked for with no device")
		return ports.StopAnswer{}, nil
	}
	c, out, errOut := s.request(t, `{"headless":true,"target":"/p/Demo.xctest"}`, newArtifacts())
	reply, err := s.handle.Handle(t.Context(), c)
	if err != nil || reply.Code != 125 || !reply.Started || errOut.String() != said || out.String() != "" {
		t.Fatalf("reply %+v, %v, %q %q", reply, err, out.String(), errOut.String())
	}
	if _, err := os.Stat(filepath.Dir(s.tree)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("staged with no device: %v", err)
	}
}

// Test bundles run on each iOS that this box has set up with the user's XCTest files. Every other one is refused in one sentence before
// anything is staged, and the default one, named by any of its names, is a run like every other.
func TestTheIOSThatTestBundlesRunOn(t *testing.T) {
	t.Parallel()
	const other = "--variant=runtime.ios-99.0-99Z99-arm64"
	for name, c := range map[string]struct{ args, kind, message, ran string }{
		"another":                {args: `"runtime":"99.0"`, ran: other},
		"another by its build":   {args: `"runtime":"99Z99","variant":"scale.1"`, ran: "--variant=scale.1+runtime.ios-99.0-99Z99-arm64"},
		"by the variant":         {args: `"variant":"runtime.ios-99.0-99Z99-arm64+scale.1"`, ran: "--variant=scale.1+runtime.ios-99.0-99Z99-arm64"},
		"without XCTest":         {`"runtime":"97.0"`, "unsupported", "iOS 97.0 (97Z97) has no XCTest files of your Xcode yet, so it runs no tests.", ""},
		"not set up":             {`"runtime":"98.0"`, "unsupported", "iOS 98.0 (98Z98) is not set up on this box for this kit.", ""},
		"data only":              {`"runtime":"27.2"`, "unsupported", "iOS 27.2 (24B8117) is data only in this kit: it runs no tests.", ""},
		"none of the kit's":      {`"runtime":"28.0"`, "usage", `This kit has no iOS runtime "28.0".`, ""},
		"a phone of another iOS": {`"device_type":"folds"`, "unsupported", "The folds device type needs iOS 99.0 or later, and without --runtime a phone runs iOS 26.5.", ""},
		"a phone it runs not":    {`"device_type":"odd","runtime":"99.0"`, "unsupported", "Apple's iOS 99.0 (99Z99) does not run the odd device type.", ""},
		"a phone on its iOS":     {args: `"device_type":"folds","runtime":"99.0"`, ran: other},
		"the default one":        {args: `"runtime":"26.5"`},
		"the default by key":     {args: `"runtime":" 23F77 "`},
		"no word":                {args: `"variant":"scale.1"`, ran: "--variant=scale.1"},
		"the default, a variant": {args: `"runtime":"26.5","variant":"scale.1"`, ran: "--variant=scale.1"},
	} {
		s := newTestStage(t)
		s.handle.Types = func() ([]lifecycle.DeviceType, error) {
			return []lifecycle.DeviceType{{ID: "folds", Posture: json.RawMessage(`"open"`), RequiresRuntime: json.RawMessage(`"99.0"`)},
				{ID: "odd", ModelIdentifier: json.RawMessage(`"iPhone0,1"`)}}, nil
		}
		s.handle.Runtimes = func() ([]lifecycle.Runtime, error) {
			rts, err := kitRuntimes()
			for i := range rts {
				rts[i].Tests = rts[i].Derived
			}
			rts[1].NotModels = []string{"iPhone0,1"}
			bare := rts[1] // set up, without XCTest's files
			bare.Tests, bare.Key, bare.Version, bare.Build = false, "ios-97.0-97Z97", "97.0", "97Z97"
			return append(rts, bare), err
		}
		var ran []string
		s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			ran = in.Argv
			summaryOf(t, in, passing())
			return ports.StopAnswer{"device": json.RawMessage(`"u1002-d1"`), "same_paths": json.RawMessage(`[]`)}, nil
		}
		req, out, _ := s.request(t, `{"target":"/home/a/Products/Demo.xctestrun",`+c.args+`}`, newArtifacts())
		if _, err := s.handle.Handle(t.Context(), req); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		obj := answerOf(t, out)
		if c.kind == "" {
			said := ""
			for _, word := range ran {
				if strings.HasPrefix(word, "--variant") || strings.HasPrefix(word, "--runtime") {
					said += word
				}
			}
			if ran == nil || said != c.ran {
				t.Errorf("%s: %v ran %q", name, obj, ran)
			}
			continue
		}
		message, _ := obj["message"].(string)
		if ran != nil || obj["error"] != c.kind || !strings.Contains(message, c.message) {
			t.Errorf("%s: %v, ran %q", name, obj, ran)
		}
	}
}

// The way out of an iOS without XCTest's files is one that works: they come from the default iOS when that has them, else from the user's Xcode.
func TestAnIOSWithoutXCTestNamesTheWayThatGivesIt(t *testing.T) {
	t.Parallel()
	for given, want := range map[bool]string{true: `"next":"frostline setup --runtime 99.0"`, false: "--xctest-platform, as root: every iOS on this machine"} {
		s := newTestStage(t)
		s.handle.Runtimes = func() ([]lifecycle.Runtime, error) {
			rts, err := kitRuntimes()
			rts[0].Tests = given
			return rts, err
		}
		req, out, _ := s.request(t, `{"target":"/home/a/Products/Demo.xctestrun","runtime":"99.0"}`, newArtifacts())
		if _, err := s.handle.Handle(t.Context(), req); err != nil {
			t.Fatal(err)
		}
		said, err := json.Marshal(answerOf(t, out))
		if err != nil || !strings.Contains(string(said), want) {
			t.Errorf("the default iOS has them: %v: %s", given, said)
		}
	}
}
