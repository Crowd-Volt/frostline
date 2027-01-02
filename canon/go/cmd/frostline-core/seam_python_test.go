package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"maps"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/adapters/pyruntime"
	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// Every command line the Go core hands to Python, run for real: the core's own adapters build it, the real CLI is started with
// it, and its real argparse parsers are watched (testdata/observe_cli.py). Nothing of Python is stubbed. An argv the parser
// does not take, a field the step does not know and a protocol of another version each fail here. Before this, the verbs' tests
// stubbed the runner, so `test xctest` sent a doubled verb for a day (#1952).
//
// Each test shares one core and runs its command lines one after another, so the five tests start at most five Pythons at once
// beside the package's other parallel tests. Running every command line in parallel did not work: a hundred cores starting Python
// at once starved the package's timing tests under the race detector.

// seam is one core's view of the Python runtime: its runner, and the log of what the real parsers were asked.
type seam struct {
	runner *pyruntime.Runner
	store  *sqlite.Store
	verbs  map[string]service.Handler
	state  string
	log    string
}

type parseRow struct {
	Why   string   `json:"why"`
	Words []string `json:"words"`
	OK    bool     `json:"ok"`
}

func kitRoot(t *testing.T) string {
	t.Helper()
	kit, err := filepath.Abs(filepath.Join("..", "..", "..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	return filepath.Join(kit, "canon")
}

// newSeam is a real core: its verbs wired as production wires them over a runner of the kit's real CLI, and served on the socket the
// Python steps call back on (their session store and process query are the core's).
func newSeam(t *testing.T) *seam {
	t.Helper()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	kit, own := kitRoot(t), t.TempDir()
	observe, err := filepath.Abs(filepath.Join("testdata", "observe_cli.py"))
	must(t, err)
	s := &seam{log: filepath.Join(own, "parses.jsonl"), state: filepath.Join(own, "state"), store: testOwners(t), verbs: map[string]service.Handler{}}
	must(t, os.Mkdir(s.state, 0o700))
	wrapper := filepath.Join(own, "frostline")
	script := "#!/bin/sh\nexec python3 -B '" + observe + "' '" + s.log + "' '" + filepath.Join(kit, "stack", "tools") + "' \"$@\"\n"
	must(t, writeExec(wrapper, []byte(script), 0o700))
	uid, account := me(t)
	run := filepath.Dir(shortSocket(t)) // a socket's path is short
	must(t, os.Mkdir(filepath.Join(run, "frostline"), 0o700))
	s.runner = &pyruntime.Runner{Wrapper: wrapper, Home: kit, State: s.state, Account: account, UserHome: own, RuntimeDir: run}
	bridge := &legacyBridge{r: s.runner, owners: s.store, procRoot: "/proc"}
	bridge.archives.sessions = s.store
	cat := catalog()
	families, closeNatives, err := coreFamilies(t.Context(), bridge, s.store, cat,
		func(string) (uint32, error) { return 0, errors.New("not a member") }, nil, newBlobStore(s.state, &bridge.archives),
		kit, s.state, uid, model.Owner(account))
	must(t, err)
	t.Cleanup(func() { _ = closeNatives() })
	for _, family := range families {
		for i := range family.Verbs {
			s.verbs[family.Verbs[i].Name] = family.Verbs[i].Handle
		}
	}
	natives, err := service.NewFamilies(families...)
	must(t, err)
	manifest, err := service.ManifestFromSchema(cat)
	must(t, err)
	keep, err := service.ParseEnvKeep([]byte(`["NO_COLOR"]`))
	must(t, err)
	decoders := service.SchemaDecoders(cat)
	maps.Copy(decoders, service.NativeDecoders(cat))
	srv, err := service.NewServer(&service.Config{Admission: local.NewAdmission(uid, account), Verbs: manifest, Decoders: decoders,
		EnvKeep: keep, Natives: natives, Reads: newStatusDeps(kit, s.state, s.store), Log: slog.New(slog.DiscardHandler)})
	if err != nil || srv == nil {
		t.Fatal("the core:", err)
	}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: filepath.Join(run, "frostline", "core.sock"), Net: "unix"})
	must(t, err)
	must(t, local.PassSenders(listener))
	must(t, srv.Step(service.EvOpened))
	must(t, srv.Step(service.EvProbed))
	served := make(chan error, 1)
	go func() { served <- srv.Serve(listener) }()
	t.Cleanup(func() {
		srv.Stop()
		_ = listener.Close()
		<-served
	})
	return s
}

// call is one command line as a caller types it: through the front's parser, the core's decoder and the verb the core serves it
// with. It answers the exit code and what the caller read.
func (s *seam) call(t *testing.T, line []string, edit func(*service.Request)) (int, string, string) {
	t.Helper()
	cat := catalog()
	parsed, err := argparse.Parse(cat, line, argparse.Options{})
	if err != nil {
		t.Fatalf("%q: the front: %v", line, err)
	}
	var flowEnv map[string]string
	var transfer *callerio.Transfer
	if parsed.Verb == "test flow" { // as the front: the flow's environment leaves the words, and its folder goes as a tar
		flowEnv, err = callerio.FlowEnv(t.Context(), parsed.Args, t.TempDir(), strings.NewReader(""))
		must(t, err)
		transfer, err = callerio.Prepare(t.Context(), cat.Parser(parsed.Verb), parsed.Args, t.TempDir(), false)
		if err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		t.Cleanup(transfer.Close)
	}
	raw, err := schema.EncodeArgs(parsed.Verb, parsed.Args)
	if err != nil {
		t.Fatalf("%q: %v", line, err)
	}
	verb := cat.RouteVerb(line) // as the front names the call: `test flow` is the verb `test`
	decode := service.NativeDecoders(cat)[verb]
	if decode == nil {
		t.Fatalf("%q: the front routes it as %q, which the core does not serve (help %q)", line, verb, parsed.Help)
	}
	args, err := decode(raw)
	if err != nil {
		t.Fatalf("%q: the core: %v", line, err)
	}
	var out, errOut strings.Builder
	uid, account := me(t)
	req := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: account, UID: uid}},
		Verb: wire.VerbName(verb), Device: "seam-d1", Args: args, Output: wire.OutputJSON, Stdout: &out, Stderr: &errOut}
	if transfer != nil {
		req.FlowEnv, req.InputFile, req.InputKind = flowEnv, transfer.Files[0], transfer.Specs[0].Kind
	}
	if edit != nil {
		edit(req)
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	reply, err := s.verbs[verb](ctx, req)
	if err != nil {
		t.Logf("%q: %v", line, err)
		return -1, out.String(), errOut.String()
	}
	return reply.Code, out.String(), errOut.String()
}

// parses reads and clears the log.
func (s *seam) parses(t *testing.T) []parseRow {
	t.Helper()
	raw, err := os.ReadFile(s.log)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	must(t, err)
	must(t, os.Remove(s.log))
	var rows []parseRow
	for line := range strings.Lines(string(raw)) {
		var row parseRow
		must(t, json.Unmarshal([]byte(line), &row))
		rows = append(rows, row)
	}
	return rows
}

// refused fails on every command line of the call the real parser did not take.
func refused(t *testing.T, rows []parseRow) {
	t.Helper()
	for _, row := range rows {
		if !row.OK {
			t.Errorf("the real parser refused %q: %s", row.Words, row.Why)
		}
	}
}

// accepted fails unless the real parser took every command line of the call, and one of them holds each of the wanted words in a row.
func (s *seam) accepted(t *testing.T, want ...[]string) {
	t.Helper()
	rows := s.parses(t)
	refused(t, rows)
	for _, words := range want {
		if !slices.ContainsFunc(rows, func(row parseRow) bool { return holds(row.Words, words) }) {
			t.Errorf("no command line with %q reached the real parser: %v", words, rows)
		}
	}
}

func holds(line, words []string) bool {
	for i := 0; i+len(words) <= len(line); i++ {
		if slices.Equal(line[i:i+len(words)], words) {
			return true
		}
	}
	return false
}

// spoke fails a step whose answer shows the two sides disagree about the call itself: a command or request Python does not know,
// a field it does not take, another protocol version, a crash, or an answer Go cannot read. A refusal of the box (no session, no
// such app) is an answer to a command line that was read.
func spoke(t *testing.T, err error) {
	t.Helper()
	if err == nil {
		return
	}
	text := err.Error()
	var refused *ports.StopFailure
	if errors.As(err, &refused) {
		text = refused.Class + ": " + refused.Message
		if refused.Class == "internal" {
			t.Errorf("the step failed as a defect: %s %v", text, refused.Fields)
		}
	}
	for _, disagreement := range []string{
		"unknown command", "the runtime has no request", "is not asked with", "of its protocol", "is asked with the words",
		"Traceback", "printed no answer", "is not as expected", "unrecognized arguments", "invalid choice",
	} {
		if strings.Contains(text, disagreement) {
			t.Errorf("the core and the step disagree: %s", text)
		}
	}
}

// seamStep is one method of a ports adapter over Python, called as the core calls it.
type seamStep struct {
	call func(ctx context.Context, s *seam, as ports.RunAs) error
	// parsed are word runs one of which the real parser must see: the step's own command line, and the one inside it.
	parsed [][]string
}

func seamSteps(t *testing.T) map[string]seamStep {
	t.Helper()
	runtime := func(s *seam) pyruntime.Runtime { return pyruntime.Runtime{CLI: s.runner, Jobs: s.runner} }
	app, label, one := "Demo", "x", 1.0
	boot := ports.BootSpec{App: &app, Label: &label, Timeout: &one}
	// a Code Mode caller's launch carries the core's recipe mark: the real step must take it
	marked := func(as ports.RunAs) *ports.BootSpec {
		spec := boot
		spec.RecipeReadOnly = as.RunOwnerOnly
		return &spec
	}
	step := func(serves string, inner ...string) [][]string {
		want := [][]string{{"_runtime", serves}}
		if len(inner) > 0 {
			want = append(want, inner)
		}
		return want
	}
	run := func(err error) error { return err }
	return map[string]seamStep{
		"Runtime.Admit": {parsed: step("up", "up"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			return runtime(s).Admit(ctx, as, marked(as))
		}},
		"Runtime.Boot": {parsed: step("up", "up"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Boot(ctx, as, marked(as))
			return run(err)
		}},
		"Runtime.Prepare": {parsed: step("up", "up"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			runtime(s).Prepare(as, 1) // the real step loads, waits, and reads this launch's request
			_, err := runtime(s).Boot(ctx, as, marked(as))
			return run(err)
		}},
		"Runtime.Dismiss": {parsed: step("up", "up"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			runtime(s).Prepare(as, 1)
			runtime(s).Dismiss(as) // it leaves without a word, and the launch starts its own
			_, err := runtime(s).Boot(ctx, as, marked(as))
			return run(err)
		}},
		"Runtime.Settle": {parsed: step("up", "up"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			// the token is what Boot hands back (up_effects.carry), here of a launch whose run left nothing
			token, err := json.Marshal(map[string]any{"session": "gone", "run": s.state + "/runs/gone", "pid": 0, "device": as.Device,
				"budget": 1, "wait_s": 0, "app_seconds": 1, "lifetime": 1, "free_gb": 1, "cache_warning": nil, "moved": nil, "warm": nil,
				"recipe_app": nil, "given": map[string]any{}, "replayed": nil, "t_start": 1, "app": "Demo", "variant": nil,
				"bg_frozen": false, "standby": false, "no_wait": true})
			if err != nil {
				return err
			}
			_, err = runtime(s).Settle(ctx, as, marked(as), &ports.Launch{Token: token}, ports.Observed{})
			return run(err)
		}},
		"Runtime.Relaunch": {parsed: step("relaunch", "relaunch"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Relaunch(ctx, as, &ports.RelaunchSpec{App: &app, Timeout: &one})
			return run(err)
		}},
		"Runtime.Start": {parsed: [][]string{{"_cache-kick", "--after-down"}}, call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			started, err := runtime(s).Start(ctx, as, ports.JobAfterDown) // detached: its parse is read once it has ended
			if err != nil {
				return err
			}
			select {
			case <-started.Exited:
				return nil
			case <-ctx.Done():
				return fmt.Errorf("the job did not end: %w", ctx.Err())
			}
		}},
		"Runtime.Status": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Status(ctx, as)
			return run(err)
		}},
		"Runtime.Background": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Background(ctx, as)
			return run(err)
		}},
		"Runtime.AppPID": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).AppPID(ctx, as)
			return run(err)
		}},
		"Runtime.Stats": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Stats(ctx, as, 0.1)
			return run(err)
		}},
		"Runtime.RunDone": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).RunDone(ctx, as, "gone")
			return run(err)
		}},
		"Runtime.Threads": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Threads(ctx, as, 0.1)
			return run(err)
		}},
		"Runtime.WayOut": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).WayOut(ctx, as, 8_600_000_000, 12_000_000_000)
			return run(err)
		}},
		"Runtime.Doctor": {parsed: step("state"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Doctor(ctx, as, &ports.DoctorQuery{})
			return run(err)
		}},
		"Runtime.Appearance": {parsed: step("device"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Appearance(ctx, as, "dark", "1")
			return run(err)
		}},
		"Runtime.Rotate": {parsed: step("device"), call: func(ctx context.Context, s *seam, as ports.RunAs) error {
			_, err := runtime(s).Rotate(ctx, as, "portrait")
			return run(err)
		}},
		"Runtime.WarmApp": {parsed: [][]string{{"_warm-app", "--app=/p/Demo.app", "--name=-Demo", "--bundle-id=-com.example.demo", "--no-warm", "--own-localhost"}},
			call: func(ctx context.Context, s *seam, as ports.RunAs) error {
				_, err := runtime(s).WarmApp(ctx, as, &ports.WarmSpec{Path: "/p/Demo.app", Name: "-Demo", BundleID: "-com.example.demo", OwnLocalhost: true})
				return run(err)
			}},
	}
}

// Every method of the typed protocol (and the warm-up beside it) against the real Python runtime. A method added to the adapter
// with no row here fails.
func TestEveryRuntimeStepReachesTheRealPython(t *testing.T) {
	t.Parallel()
	steps := seamSteps(t)
	kind := reflect.TypeOf(pyruntime.Runtime{})
	var methods []string
	for i := range kind.NumMethod() {
		methods = append(methods, "Runtime."+kind.Method(i).Name)
	}
	var rows []string
	for name := range steps {
		rows = append(rows, name)
	}
	slices.Sort(rows)
	if !slices.Equal(methods, rows) {
		t.Fatalf("the adapter's methods %v, the rows here %v", methods, rows)
	}
	s := newSeam(t)
	for name, row := range steps {
		for _, as := range []ports.RunAs{{Device: "seam-d1"}, {Device: "seam-d1", RunOwnerOnly: true}} {
			t.Run(name+map[bool]string{true: "/code-mode"}[as.RunOwnerOnly], func(t *testing.T) {
				ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
				defer cancel()
				spoke(t, row.call(ctx, s, as))
				s.accepted(t, row.parsed...)
			})
		}
	}
}

// companions are the flags a flag is refused without.
var companions = map[string][]string{
	"--keychain": {"--clear-state"}, "--keep-keychain": {"--clear-state"}, "--force": {"--clear-state"}, "--same-path-rw": {"--same-path=/tmp/seam"},
	"--test-iterations": {"--retry-tests-on-failure"},
}

// flagLines are one line per flag the verb takes, each with a value both sides' grammars accept.
func flagLines(t *testing.T, verb string, base ...string) map[string][]string {
	t.Helper()
	values := map[string]string{
		"--minutes": "5", "--timeout": "5", "--ui-timeout": "5", "--deadline": "30", "--queue": "30", "--time-scale": "2", "--location": "37.33,-122.03", "--requires": "keychain",
		"--status-bar-time": "9:41", "--app": "Demo", "--secret-env": "SEAM_TOKEN", "--secret-arg": "SEAM_TOKEN", "--cpus": "auto",
		"--app-arg": "-seam=1", "--name": "-Seam", "--label": "-x y", "--idle": "none", "--standby-idle": "60", "--from": "other",
		"--fixture-route": "a.example.com=127.0.0.1:9", "--language": "en", "--locale": "en_US", "--timezone": "UTC", "--date": "2027-12-31",
		"--take-over-data": "other", "--device-type": "iPhone 17", "--runtime": "ios-26.5-23F77-arm64", "--variant": "default", "--output": "/caller/out",
		"--failure-as": "/caller/failure.png", "--flow-root": "/caller", "--app-id": "com.example.demo", "--secrets": "env", "--env": "K=V",
		"--xctestrun": "/p/Demo.xctestrun", "--target": "Demo", "--max-iterations": "2", "--max-tests-per-session": "auto",
		"--no-progress-retries": "1", "--test-iterations": "2", "--keep-products": "/caller/products", "--test-hang": "60", "--stall": "60",
		"--evidence-dir": "/caller/evidence", "--junit": "/caller/junit.xml", "--same-path": "/tmp/seam", "--path-alias": "/tmp/a=/tmp/b",
		"--devices": "2", "--config": "/caller/config.yaml", "--pin": "e2e/*", "--include-tags": "smoke", "--exclude-tags": "slow", "--timings": "/caller/summary.json",
		"--state": "0123456789ab:start", "--until": "1", "--private": "/caller/key",
		"--sleep-idle": "3",
		"--only":       "DemoTests/testOne", "--part": "0123456789abcdef:only:0",
	}
	lines := map[string][]string{"": base}
	grammar := catalog().Parser(verb)
	if grammar == nil {
		t.Fatalf("no grammar for %s", verb)
	}
	for _, arg := range grammar.Arguments {
		if len(arg.Flags) == 0 || arg.Action == "help" || arg.IOKind == schema.EnvFile || arg.Front { // a front's flag: service/args.go refuses it
			continue
		}
		flag := arg.Flags[len(arg.Flags)-1]
		line := append(slices.Clone(base), flag)
		switch {
		case arg.Action == "storetrue":
		case len(arg.Choices) > 0:
			line = append(line, strings.Trim(string(arg.Choices[0]), `"`))
		case values[flag] != "":
			line[len(line)-1] = flag + "=" + values[flag]
		default:
			t.Fatalf("%s %s: give the seam test a value for this flag", verb, flag)
		}
		lines[flag] = append(line, companions[flag]...)
	}
	return lines
}

// Every flag of `up` and `relaunch`, typed, reaches the real Python parser as the words the core writes for it.
func TestEveryLaunchFlagReachesTheRealPythonGrammar(t *testing.T) {
	t.Parallel()
	s := newSeam(t)
	for _, verb := range []string{"up", "relaunch"} {
		base := []string{verb}
		if verb == "up" {
			base = append(base, "Demo")
		}
		lines := flagLines(t, verb, base...)
		if verb == "up" {
			lines["--clear-state --force"] = []string{"up", "Demo", "--clear-state", "--force"}
		}
		for flag, line := range lines {
			t.Run(verb+" "+flag, func(t *testing.T) {
				code, out, _ := s.call(t, line, nil)
				if rows := s.parses(t); len(rows) == 0 && coreAlone[verb+" "+flag] == "" {
					t.Fatalf("%q: the core answers without the runtime, so this line proves nothing: %d %s", line, code, out)
				} else {
					refused(t, rows)
				}
			})
		}
	}
}

// A take, a flow and a warm-up, typed, through the verbs the core serves them with: the capture step, `test flow` and the words
// inside them are the real parser's to take.
func TestTheRecordAndFlowCommandLinesReachTheRealPython(t *testing.T) {
	t.Parallel()
	for name, line := range map[string][]string{
		"record":     {"record", "/caller/take", "--seconds", "1"},
		"background": {"record", "/caller/take", "--background", "--seconds", "1"},
	} {
		t.Run(name, func(t *testing.T) {
			s := newSeam(t)
			boot, err := recordBootID()
			must(t, err)
			seedSession(t, s.store, "seam-d1", fmt.Appendf(nil, `{"id":"seam","state":"ready","boot_id":%q,"supervisor_pid":%d,"supervisor_ino":%d}`,
				boot, os.Getpid(), selfIno(t)))
			code, out, errOut := s.call(t, line, nil)
			phase := map[bool]string{true: "start", false: "run"}[name == "background"]
			s.accepted(t, []string{"_record-capture", phase}, []string{"record", "--seconds=1"})
			t.Log(code, out, errOut)
		})
	}
}

// `test xctest` from the command line a caller types to the answer of the real Python `_test-step`, every flag on a listing and
// the three phases. Only the unpacking of the caller's products is a test's.
func TestTheXCTestCommandLinesReachTheRealPythonStep(t *testing.T) {
	t.Parallel()
	s := newSeam(t)
	run := func(t *testing.T, line []string) (int, string, string, []parseRow) {
		t.Helper()
		made := filepath.Join(t.TempDir(), "products.tar")
		must(t, os.WriteFile(made, nil, 0o600))
		input, err := os.Open(made) //nolint:gosec // the test's own file
		must(t, err)
		t.Cleanup(func() { _ = input.Close() })
		verb := &lifecycleverbs.Test{Runner: pyruntime.Tester{CLI: s.runner}, Extract: emptyBundleProducts,
			Work: &fake.Workspace{Dir: t.TempDir(), Device: filepath.Join(t.TempDir(), "device-io")}}
		verb.Judge = func() service.Judge { return service.Judge{} }
		s.verbs["test"] = verb.Handle
		code, out, errOut := s.call(t, line, func(r *service.Request) { r.InputFile, r.InputKind = input, wire.FDInDir })
		return code, out, errOut, s.parses(t)
	}
	// each answer is one only a parsed command line gets: a listing, the refusal of a box without Apple's XCTest files,
	// and the headless runner looking for its device (there is none in this state folder)
	for name, want := range map[string]struct {
		said, stderr string
		line         []string
		code         int
	}{
		"list":     {line: []string{"test", "xctest", "/p/Demo.xctestrun", "--list", "--json"}, said: `"target":"Demo"`},
		"run":      {line: []string{"test", "xctest", "/p/Demo.xctestrun", "--json"}, code: 2, said: "needs your Xcode's XCTest files"},
		"force":    {line: []string{"test", "xctest", "/p/Demo.xctestrun", "--clear-state", "--force"}, code: 2, said: "needs your Xcode's XCTest files"},
		"headless": {line: []string{"test", "xctest", "--headless", "/p/Demo.xctestrun", "--json"}, code: 125, stderr: "no device is up"},
	} {
		t.Run(name, func(t *testing.T) {
			code, said, stderr, rows := run(t, want.line)
			refused(t, rows)
			if code != want.code || !strings.Contains(said, want.said) || !strings.Contains(stderr, want.stderr) {
				t.Errorf("%q: exit %d, want %d\nstdout %s\nstderr %s", want.line, code, want.code, said, stderr)
			}
		})
	}
	for flag, line := range flagLines(t, "test xctest", "test", "xctest", "/p/Demo.xctestrun") {
		t.Run("flag "+flag, func(t *testing.T) {
			code, said, stderr, rows := run(t, line)
			refused(t, rows)
			if len(rows) == 0 && coreAlone["test xctest "+flag] == "" {
				t.Errorf("%q: the core answers without the step, so this line proves nothing: %d %s %s", line, code, said, stderr)
			}
		})
	}
}

// coreAlone are the flag lines the core answers itself, before any step, each with why.
var coreAlone = map[string]string{
	"test flow --secrets":      "--secrets is for .json flows, which run on the caller's machine: a YAML flow is refused it",
	"test flow --devices":      "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --config":       "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --include-tags": "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --exclude-tags": "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --pin":          "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --timings":      "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --adopt-up":     "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --device-type":  "a suite runs in the front (cli/suite): the core refuses its flags",
	"test flow --runtime":      "a suite runs in the front (cli/suite): the core refuses its flags",
	"test xctest --runtime":    "the core turns it into the variant token that names that iOS, as up's: the step is told by --variant (lifecycle/test.go)",
	"up --state":               "up --state is the core's (upstate.go): a copy taken or a replay, never the runtime's launch",
	"up --paused":              "--paused is up --state's: the core refuses it alone",
	"up --posture":             "a phone with one screen does not fold: the core refuses the word for it before any launch (lifecycle/runtime.go)",
	"up --private":             "the word of a private device is the core's alone: the runtime is never told of it (privatedevice.go)",
}

// Every flag of `test flow`, typed with the flow's folder: the words reach the real parser as the core writes them.
func TestEveryFlowFlagReachesTheRealPythonGrammar(t *testing.T) {
	t.Parallel()
	s := newSeam(t)
	file := filepath.Join(t.TempDir(), "flow.yaml")
	must(t, os.WriteFile(file, []byte("appId: com.example.demo\n---\n- launchApp\n"), 0o600))
	for flag, line := range flagLines(t, "test flow", "test", "flow", file) {
		if flag == "--flow-root" { // the front stages from the root it names: it must exist and hold the flow
			line[len(line)-1] = "--flow-root=" + filepath.Dir(file)
		}
		t.Run("flag "+flag, func(t *testing.T) {
			code, said, stderr := s.call(t, line, nil)
			rows := s.parses(t)
			refused(t, rows)
			if len(rows) == 0 && coreAlone["test flow "+flag] == "" {
				t.Errorf("%q: the core answers without the engine, so this line proves nothing: %d %s %s", line, code, said, stderr)
			}
		})
	}
}

// emptyBundleProducts lays out a products folder whose one test bundle is an arm64 Mach-O with no load commands.
func emptyBundleProducts(_ context.Context, copyIn func(io.Writer, int64) (int64, error), _ int64, dst string, _ func(int) error) error {
	if _, err := copyIn(io.Discard, 1<<20); err != nil {
		return err
	}
	plist := func(body string) []byte {
		return []byte(`<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>` + body + `</dict></plist>`)
	}
	mach := make([]byte, 32)
	for i, word := range []uint32{0xfeedfacf, 0x0100000c, 0, 8} { // magic, arm64, subtype, bundle
		binary.LittleEndian.PutUint32(mach[4*i:], word)
	}
	if err := os.MkdirAll(filepath.Join(dst, "Demo.xctest"), 0o700); err != nil {
		return err
	}
	for name, data := range map[string][]byte{
		"Demo.xctestrun": plist(`<key>Demo</key><dict><key>BlueprintName</key><string>Demo</string>` +
			`<key>TestBundlePath</key><string>__TESTROOT__/Demo.xctest</string></dict>`),
		"Demo.xctest/Info.plist": plist(`<key>CFBundleExecutable</key><string>Demo</string>`),
		"Demo.xctest/Demo":       mach,
	} {
		if err := os.WriteFile(filepath.Join(dst, name), data, 0o600); err != nil {
			return err
		}
	}
	return nil
}
