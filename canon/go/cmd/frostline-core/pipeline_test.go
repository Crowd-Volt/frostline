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
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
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
	families, closeNatives, err := coreFamilies(t.Context(), bridge, store, cat,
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

// walkRuns keeps the lines the call log writes. A write waits for hold to close, when there is one: a disk that holds it up
// after the row's run is pinned. holdPin holds it up before (a stuck store read or folder open). writing counts the writes held
// up now, most the most at once.
type walkRuns struct {
	hold    chan struct{}
	holdPin chan struct{}
	lines   []string
	writing atomic.Int32
	most    atomic.Int32
	mu      sync.Mutex
}

// errLateRow is walkRuns' answer to a row pinned after its call let the device go.
var errLateRow = errors.New("late row dropped")

func (r *walkRuns) RecordCall(_ context.Context, _ model.DeviceID, line func(model.TimeScale) []byte, pin func() bool) error {
	n := r.writing.Add(1)
	defer r.writing.Add(-1)
	for m := r.most.Load(); n > m && !r.most.CompareAndSwap(m, n); m = r.most.Load() {
	}
	if r.holdPin != nil {
		<-r.holdPin
	}
	if pin != nil && !pin() {
		return errLateRow
	}
	if r.hold != nil {
		<-r.hold
	}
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
	runs = &walkRuns{}
	sock, logs = walkBoxWith(t, natives, runs)
	return sock, runs, logs
}

// walkBoxWith is walkBox writing the call log to runs; each with changes the server's config before it starts.
func walkBoxWith(t *testing.T, natives *service.Natives, runs *walkRuns, with ...func(*service.Config)) (sock string, logs *lockedBuffer) {
	t.Helper()
	uid, _ := me(t)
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
	logs = &lockedBuffer{}
	cfg := &service.Config{Admission: local.NewAdmission(uid, "test"),
		Reads: newStatusDeps("", state, testOwners(t)), Verbs: verbs, Decoders: decoders, EnvKeep: keep, Natives: natives,
		CallLog: calllog.New(runs), Log: slog.New(slog.NewTextHandler(logs, nil))}
	for _, change := range with {
		change(cfg)
	}
	srv, err := service.NewServer(cfg)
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
	return sock, logs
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
		"key": `{"name":"return","count":1}`, "type": `{"text":"hello","check":true,"verify":true}`, "gesture": `{"kind":"drag","values":["1","2","3","4"]}`,
		"record": `{"out":"/caller/take"}`, "expect": `{"visible":["Done"]}`, "wait": `{"label":"Done"}`, "look": `{"out":"/caller/shot.png"}`,
		"device appearance": `{"style":"dark"}`, "device rotate": `{"orientation":"portrait"}`, "device posture": `{"state":"half"}`}[name]
	if !given {
		body = `{}`
	}
	c := call(name, device, body, nil)
	// The call and its descriptor are made before the dial: the core gives a connection CallReadLimit (5 s) to send its call frame,
	// and on a loaded check box making the fixture file between the dial and the send took longer (sendmsg: broken pipe).
	var fixture string
	switch name {
	case "app add", "test": // an app folder's or the test products' tar comes in a descriptor
		fixture = fixtureFile(t, "app-*.tar", "")
		c.Args = json.RawMessage(`{"source":"/caller/Demo.app"}`)
		c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInDir}}
		if name == "test" {
			c.Args = json.RawMessage(`{"action":"xctest","target":"/caller/Products/run.xctestrun"}`)
			c.FDs = []wire.FDSpec{{Name: "target", Kind: wire.FDInDir}}
		}
	case "state push": // a file comes in a descriptor
		fixture = fixtureFile(t, "push-*.bin", "")
		c.Args = json.RawMessage(`{"app":"Demo","source":"/caller/f"}`)
		c.FDs = []wire.FDSpec{{Name: "source", Kind: wire.FDInFile}}
	case "gesture": // the paths file of a multitouch comes in a descriptor
		fixture = fixtureFile(t, "gesture-*.json", `[[[0,10,10],[300,20,20]]]`)
		c.Args = json.RawMessage(`{"kind":"multitouch","values":["/caller/gesture.json"]}`)
		c.FDs = []wire.FDSpec{{Name: "values-0", Kind: wire.FDInFile}}
	}
	var files []*os.File
	if fixture != "" {
		ro, err := os.Open(fixture) //nolint:gosec // a fixture of this test
		must(t, err)
		defer func() { _ = ro.Close() }()
		files = append(files, ro)
	}
	w := dial(t, sock)
	must(t, w.Send(c, files...))
	return collect(t, w)
}

// fixtureFile is a new file of the test holding text.
func fixtureFile(t *testing.T, pattern, text string) string {
	t.Helper()
	f, err := os.CreateTemp(t.TempDir(), pattern)
	must(t, err)
	_, err = f.WriteString(text)
	must(t, err)
	must(t, f.Close())
	return f.Name()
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
	manifest, err := service.ManifestFromSchema(catalog())
	if err != nil || manifest == nil {
		t.Fatalf("catalog manifest: %v", err)
	}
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
		if verb, _ := manifest.Lookup(native.Name); verb.Guard.DeviceGate != "owner" && verb.Guard.Screen != nil && !*verb.Guard.Screen {
			wantRows = 0 // a verb about no device's session has no run to write into (service/call_log.go)
		}
		if len(rows) != wantRows || wantRows == 1 && !strings.Contains(rows[0], `"argv":["`+strings.ReplaceAll(native.Name, " ", `","`)) {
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
		for _, want := range []string{"verb=" + logValue(native.Name), "by=go", "repeat=" + native.Repeat.String(), "exit=0"} {
			if !strings.Contains(line, want) {
				t.Errorf("%s: served line %q misses %s", native.Name, line, want)
			}
		}
	}
}

// 12-11, lab 5: a call-log append on a saturated disk blocked for up to 6 s, and the caller waited for it. A row the disk holds up
// past the reply's short wait no longer holds the reply; it is still written, before the call lets its device go.
func TestACallLogWriteTheDiskHoldsDoesNotHoldTheReply(t *testing.T) {
	t.Parallel()
	natives, err := service.NewNatives(service.Native{Name: "look", Usage: service.NoUsage, Repeat: service.ReadOnly,
		Handle: func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
		}})
	must(t, err)
	runs := &walkRuns{hold: make(chan struct{})}
	sock, _ := walkBoxWith(t, natives, runs)
	held := time.AfterFunc(20*time.Second, func() { close(runs.hold) }) // the disk comes back long after any reply should have
	started := time.Now()
	w := dial(t, sock)
	must(t, w.Send(call("look", "d1", `{}`, nil)))
	exit := exitFrame(t, w) // as the clients do (cli/local, the Python core call): the call is over at its exit frame
	took := time.Since(started)
	if exit.Code != 0 {
		t.Fatalf("look: %+v", exit)
	}
	if took > 5*time.Second {
		t.Fatalf("the reply waited %s for the call log's write", took)
	}
	if rows := runs.rows(); len(rows) != 0 {
		t.Fatalf("a row was written while the disk held it: %q", rows)
	}
	if held.Stop() {
		close(runs.hold)
	}
	deadline := time.Now().Add(10 * time.Second)
	for len(runs.rows()) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if rows := runs.rows(); len(rows) != 1 || !strings.Contains(rows[0], `"argv":["look"]`) {
		t.Fatalf("the held row was not written once the disk came back: %q", rows)
	}
}

// awaitExit is exitFrame for a goroutine other than the test's: it returns the error.
func awaitExit(w *wire.Conn) error {
	for {
		f, files, err := w.Recv()
		for _, f := range files {
			_ = f.Close()
		}
		if err != nil {
			return err
		}
		if _, ok := f.(wire.Exit); ok {
			return nil
		}
	}
}

// heldRowBox serves a swipe (a call that takes its device's turn alone) that counts its runs, with its call log in runs.
func heldRowBox(t *testing.T, runs *walkRuns) (sock string, ran *atomic.Int32) {
	t.Helper()
	ran = &atomic.Int32{}
	natives, err := service.NewNatives(service.Native{Name: "swipe", Repeat: service.Journaled,
		Handle: func(context.Context, *service.Request) (service.Reply, error) {
			ran.Add(1)
			return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
		}})
	must(t, err)
	sock, _ = walkBoxWith(t, natives, runs)
	return sock, ran
}

// swipeTwice runs a swipe on d1 to its exit frame, then sends a second one and returns the channel its exit arrives on.
func swipeTwice(t *testing.T, sock string) <-chan error {
	t.Helper()
	first := dial(t, sock)
	must(t, first.Send(call("swipe", "d1", swipeArgs, nil)))
	if exit := exitFrame(t, first); exit.Code != 0 {
		t.Fatalf("swipe: %+v", exit)
	}
	second := dial(t, sock)
	must(t, second.Send(call("swipe", "d1", swipeArgs, nil)))
	done := make(chan error, 1)
	go func() { done <- awaitExit(second) }()
	return done
}

// SEC-2613 F4: a call whose row the disk holds up past its reply keeps its device's turn, so the device's next call runs, and its
// row is written, after that row: one device's rows stay in the order its calls ran.
func TestTheDevicesNextCallWaitsForTheLastCallsRow(t *testing.T) {
	t.Parallel()
	runs := &walkRuns{hold: make(chan struct{})}
	sock, ran := heldRowBox(t, runs)
	done := swipeTwice(t, sock)
	time.Sleep(300 * time.Millisecond) // well inside recordHold (1 s)
	if n := ran.Load(); n != 1 {
		t.Fatalf("the device's next call ran (%d runs) while the last call's row was unwritten", n)
	}
	close(runs.hold)
	select {
	case err := <-done:
		must(t, err)
	case <-time.After(15 * time.Second):
		t.Fatal("the next call did not run once the row was written")
	}
	if n := ran.Load(); n != 2 {
		t.Fatalf("%d runs", n)
	}
}

// SEC-2613 F1: a row that is never written (a stuck disk) keeps the device's turn for recordHold (1 s) only; then the device's next
// call runs.
func TestARowTheDiskNeverWritesHoldsTheDeviceOnlyBriefly(t *testing.T) {
	t.Parallel()
	runs := &walkRuns{hold: make(chan struct{})}
	sock, ran := heldRowBox(t, runs)
	t.Cleanup(func() { close(runs.hold) }) // the disk comes back only at the end
	done := swipeTwice(t, sock)
	select {
	case err := <-done:
		must(t, err)
	case <-time.After(10 * time.Second):
		t.Fatal("an unwritten row held the device's turn")
	}
	if n := ran.Load(); n != 2 {
		t.Fatalf("%d runs", n)
	}
}

// SEC-2613 D2: a disk that stays stuck holds every row writer; past service.MaxPendingRows a call's row is skipped with a counted
// Warn instead of leaving one more writer behind, and the calls are still answered.
func TestRowWritersAStuckDiskHoldsStayBounded(t *testing.T) {
	t.Parallel()
	natives, err := service.NewNatives(service.Native{Name: "look", Usage: service.NoUsage, Repeat: service.ReadOnly,
		Handle: func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
		}})
	must(t, err)
	runs := &walkRuns{hold: make(chan struct{})}
	sock, logs := walkBoxWith(t, natives, runs)
	t.Cleanup(func() { close(runs.hold) }) // the disk comes back only at the end
	const callers, each = 8, 6             // service.MaxPerUID calls at once, past service.MaxPendingRows in all
	errs := make(chan error, callers*each)
	var wg sync.WaitGroup
	for c := range callers {
		wg.Go(func() {
			for range each {
				// Each call dials just before it is sent: a caller's later calls wait out held rows (recordHold each), and the
				// core closes a connection whose call frame is not in by service.CallReadLimit.
				errs <- lookOnce(sock, "d"+strconv.Itoa(c))
			}
		})
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		must(t, err)
	}
	if most := runs.most.Load(); most != service.MaxPendingRows {
		t.Fatalf("%d row writers were held up at once, want the bound %d", most, service.MaxPendingRows)
	}
	skipped := 0
	for _, line := range logs.lines() {
		if strings.Contains(line, "call log row skipped") {
			skipped++
		}
	}
	if skipped != callers*each-service.MaxPendingRows {
		t.Fatalf("%d rows skipped, want %d", skipped, callers*each-service.MaxPendingRows)
	}
}

// lookOnce sends one look on its own connection and waits for its exit; unlike dial it may run outside the test's goroutine.
func lookOnce(sock, device string) error {
	raw, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: sock, Net: "unix"})
	if err != nil {
		return err
	}
	w := wire.NewClientConn(raw)
	defer func() { _ = w.Close() }()
	if err := w.SetReadDeadline(time.Now().Add(20 * time.Second)); err != nil {
		return err
	}
	if err := w.Send(call("look", device, `{}`, nil)); err != nil {
		return err
	}
	return awaitExit(w)
}

// SEC-2613: a row whose run is not pinned (a stuck store read) by the time its call lets the device go is dropped, so it can never
// land in a run that a later call on the device (a down, then another up) made.
func TestARowNotPinnedBeforeItsCallLetsTheDeviceGoIsDropped(t *testing.T) {
	t.Parallel()
	runs := &walkRuns{holdPin: make(chan struct{})}
	sock, ran := heldRowBox(t, runs)
	if err := <-swipeTwice(t, sock); err != nil { // the second swipe runs: the first let the device go unpinned
		t.Fatal(err)
	}
	close(runs.holdPin)
	for deadline := time.Now().Add(10 * time.Second); runs.writing.Load() != 0 && time.Now().Before(deadline); {
		time.Sleep(10 * time.Millisecond)
	}
	if n := ran.Load(); n != 2 {
		t.Fatalf("%d runs", n)
	}
	if rows := runs.rows(); len(rows) > 1 { // the second's, when it was pinned before its own hold ran out
		t.Fatalf("rows %q: the first swipe's row was written after it let the device go", rows)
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
		"expect": func(context.Context, *service.Request) (service.Reply, error) {
			return service.Reply{}, &wire.Error{Code: wire.CodeBusy, Message: "the device is busy", Effect: wire.EffectNone}
		},
		"report": func(context.Context, *service.Request) (service.Reply, error) { panic("boom") },
	}
	var verbs []service.Native
	for name, handle := range failures {
		verbs = append(verbs, service.Native{Name: name, Handle: handle, Usage: service.NoUsage, Repeat: service.ReadOnly})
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
		"look":   {wire.CodeDeviceFailure, "the service failed while it served look", 20},
		"expect": {wire.CodeBusy, "the device is busy", 4},
		"report": {wire.CodeDeviceFailure, "the service failed while it served report", 20},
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

// Only status asks the pipeline for the device's session record before its handler; wait reads the record itself as it changes.
func TestOnlyStatusAsksTheReadStageForTheSession(t *testing.T) {
	t.Parallel()
	registry := productionNatives(t)
	for _, native := range registry.Verbs() {
		if native.ReadsSession != (native.Name == "status") {
			t.Errorf("%s: ReadsSession %v", native.Name, native.ReadsSession)
		}
	}
}

// logValue is a name as slog prints a field's value: quoted when it has a space (a path verb).
func logValue(name string) string {
	if strings.ContainsAny(name, " \t\"=") {
		return strconv.Quote(name)
	}
	return name
}

// A paused device's screen verb is refused at admission with the resume line, and its handler never runs; down still reaches
// its handler. The gate is the server's own (serveCall), so a verb added later is held to it without a line of its own.
func TestAPausedDeviceIsRefusedAtAdmission(t *testing.T) {
	t.Parallel()
	ran := make(chan string, 4)
	natives := stubbed(productionNatives(t), func(_ context.Context, req *service.Request) (service.Reply, error) {
		ran <- string(req.Verb)
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	})
	gate := &service.PauseGate{Paused: func(_ context.Context, device string) (bool, error) { return device == "d1", nil }}
	sock, _ := walkBoxWith(t, natives, &walkRuns{}, func(c *service.Config) { c.Pause = gate })
	r := callNative(t, sock, "tap")
	if r.exit == nil || r.exit.Error == nil || !strings.Contains(r.exit.Error.Message, "d1 is paused") ||
		!strings.Contains(r.exit.Error.Message, "nothing was done") {
		t.Fatalf("tap on a paused device: %+v", r.exit)
	}
	if !strings.Contains(string(r.exit.Error.Data), "device resume") {
		t.Errorf("the refusal names no resume: %s", r.exit.Error.Data)
	}
	if r := callNative(t, sock, "down"); r.exit == nil || r.exit.Error != nil {
		t.Fatalf("down on a paused device: %+v", r.exit)
	}
	if got := <-ran; got != "down" {
		t.Fatalf("the first handler that ran was %s, not down", got)
	}
}

// A pause that ends between a call's admission and its turn (the call waited for its slot or for the device) still refuses it:
// the gate is asked again at the turn, and a pause forgets what the gate knew, so the second answer is the host's.
func TestACallPausedWhileItWaitedIsRefusedAtItsTurn(t *testing.T) {
	t.Parallel()
	ran := make(chan string, 4)
	natives := stubbed(productionNatives(t), func(_ context.Context, req *service.Request) (service.Reply, error) {
		ran <- string(req.Verb)
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	})
	var asked atomic.Int32
	gate := &service.PauseGate{}
	gate.Paused = func(_ context.Context, device string) (bool, error) {
		if asked.Add(1) == 1 { // at admission: running, and a pause of d1 ends before the call's turn
			gate.Forget(device)
			return false, nil
		}
		return true, nil
	}
	sock, _ := walkBoxWith(t, natives, &walkRuns{}, func(c *service.Config) { c.Pause = gate })
	r := callNative(t, sock, "tap")
	if r.exit == nil || r.exit.Error == nil || !strings.Contains(r.exit.Error.Message, "d1 is paused") || asked.Load() != 2 {
		t.Fatalf("a tap paused while it waited: %+v (asked %d)", r.exit, asked.Load())
	}
	select {
	case verb := <-ran:
		t.Fatalf("%s ran on a paused device", verb)
	default:
	}
}

// sleepingHost is a phone, d1, that the core put to sleep: a wake is what it is asked for.
type sleepingHost struct {
	ports.DeviceSleeper
	asleep atomic.Bool
}

func (h *sleepingHost) State(_ context.Context, d model.DeviceID) (ports.SleepState, bool, error) {
	return ports.SleepState{Idle: time.Hour, Asleep: h.asleep.Load()}, d == "d1", nil
}

func (h *sleepingHost) Sleepers(context.Context) ([]model.DeviceID, error) {
	return []model.DeviceID{"d1"}, nil
}

func (h *sleepingHost) Wake(context.Context, model.DeviceID) (bool, error) {
	return h.asleep.Swap(false), nil
}

// drowsyHost is a phone, d1, that may sleep after a moment without a call; slept counts how often it did.
type drowsyHost struct {
	ports.DeviceSleeper
	slept atomic.Int32
}

func (h *drowsyHost) State(_ context.Context, d model.DeviceID) (ports.SleepState, bool, error) {
	return ports.SleepState{Idle: time.Millisecond}, d == "d1", nil
}

func (h *drowsyHost) Sleepers(context.Context) ([]model.DeviceID, error) {
	return []model.DeviceID{"d1"}, nil
}

func (h *drowsyHost) KeptAwake(context.Context, model.DeviceID) string { return "" }

func (h *drowsyHost) Sleep(context.Context, model.DeviceID) error { h.slept.Add(1); return nil }

func (h *drowsyHost) Wake(context.Context, model.DeviceID) (bool, error) { return false, nil }

// A phone does not fall asleep under a call that runs longer than its idle time.
func TestAPhoneStaysAwakeUntilItsCallIsOver(t *testing.T) {
	t.Parallel()
	host, sleeper := &drowsyHost{}, &service.Sleeper{}
	sleeper.Host = host
	during := make(chan int32, 1)
	natives := stubbed(productionNatives(t), func(context.Context, *service.Request) (service.Reply, error) {
		sleeper.Set("d1", time.Millisecond) //nolint:contextcheck // the sleep outlives the call
		before := host.slept.Load()
		time.Sleep(200 * time.Millisecond)
		during <- host.slept.Load() - before
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	})
	sock, _ := walkBoxWith(t, natives, &walkRuns{}, func(c *service.Config) {
		c.Pause = &service.PauseGate{Paused: func(context.Context, string) (bool, error) { return false, nil }, Sleep: sleeper}
	})
	t.Cleanup(sleeper.Close)
	if r := callNative(t, sock, "tap"); r.exit == nil || r.exit.Error != nil {
		t.Fatalf("the call: %+v", r.exit)
	}
	if n := <-during; n != 0 {
		t.Errorf("it fell asleep %d times under a call", n)
	}
}

// A call that needs its phone finds it awake when its handler runs, with nothing asked of the caller; status and device list answer
// from the core's records and let it sleep.
func TestACallWakesASleepingPhoneBeforeItsHandlerRuns(t *testing.T) {
	t.Parallel()
	host := &sleepingHost{}
	asleep := make(chan bool, 4)
	natives := stubbed(productionNatives(t), func(context.Context, *service.Request) (service.Reply, error) {
		asleep <- host.asleep.Load()
		return service.Reply{Started: true, Result: json.RawMessage(`{"ok":true}`)}, nil
	})
	sleeper := &service.Sleeper{Host: host}
	sock, _ := walkBoxWith(t, natives, &walkRuns{}, func(c *service.Config) {
		c.Pause = &service.PauseGate{Paused: func(context.Context, string) (bool, error) { return false, nil }, Sleep: sleeper}
	})
	sleeper.Start(t.Context())
	t.Cleanup(sleeper.Close)
	for _, call := range []struct {
		verb  string
		sleep bool
	}{{"tap", false}, {"look", false}, {"down", false}, {"status", true}, {"device list", true}} {
		host.asleep.Store(true)
		if r := callNative(t, sock, call.verb); r.exit == nil || r.exit.Error != nil {
			t.Fatalf("%s on a sleeping phone: %+v", call.verb, r.exit)
		}
		if got := <-asleep; got != call.sleep {
			t.Errorf("%s ran while the phone slept: %v, want %v", call.verb, got, call.sleep)
		}
	}
}
