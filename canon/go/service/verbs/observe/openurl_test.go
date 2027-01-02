package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"image/png"
	"io"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/internal/netprobe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

func shot(t *testing.T) []byte {
	t.Helper()
	var out bytes.Buffer
	if err := png.Encode(&out, image.NewRGBA(image.Rect(0, 0, 402, 874))); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

// fakeDevice is one device of `open-url` and `net probe`: what it was asked, what it answers and how the display moves.
type fakeDevice struct {
	askErr       error
	retargetErr  error      // RetargetInput's failure, when it fails
	sceneErr     error      // SetForeground's failure, when it fails
	pushErr      error      // Push's failure, when it fails
	privacyErr   error      // Privacy's failure, when it fails
	faceErr      error      // Face's failure, when it fails
	checkErr     error      // Check's failure: the device went away during the call
	awaitErr     error      // AwaitPresent's failure, when it fails
	foldErr      error      // Posture's failure, when it fails
	lockErr      error      // MarkLocked's failure, when it fails
	activityErr  error      // ContinueActivity's failure, when it fails
	mediaErr     error      // AddMedia's failure, when it fails
	locationErr  error      // Location's failure, when it fails
	bluetoothErr error      // Bluetooth's failure, when it fails
	clock        *fakeClock // the clock a wait for a presentation moves
	answers      map[string]string
	inTurn       map[string][]string // a verb's answers in order, the last repeated; before answers
	windows      []string            // window-context's answers in order, the last repeated; answers' one when empty
	observed     map[string]bool
	session      ports.URLSession
	activity     ports.ActivityState // the display host's answer to an activity request
	scenes       []bool              // each SetForeground's request, in order
	pushed       []string            // each Push's bundle and payload, in order
	push         ports.PushState     // the display host's answer to a push
	privacy      ports.PrivacyState  // the display host's answer to a privacy request
	privacies    []string            // each Privacy's action, bundle and service, in order
	face         ports.FaceState     // the display host's answer to a Face request
	faces        []string            // each Face request, "word how-long-for-the-sheet", in order
	location     ports.LocationState // the display host's answer to a location request (Points -1: the request's count)
	locations    []fakeLocation      // each Location request, in order
	netBook      []byte              // the fakes' file, nil when there is none
	netHits      []uint32            // how often each fake was met
	mediaSent    []string            // each AddMedia file as "EXT:bytes", in order
	bluetoothes  []string            // each Bluetooth request, "change:body"
	png          []byte
	presented    []ports.Presented // one per read; the last stays
	retargeted   []uint32          // each RetargetInput's context, in order
	exit         []byte            // the supervisor's record of the exit
	asked        []string
	activities   []string             // each ContinueActivity's bundle and link, in order
	postures     []lifecycle.Posture  // each Posture request, in order
	folded       ports.PostureState   // the display host's answer to a Posture request
	media        ports.MediaState     // the import helper's answer to AddMedia (Photos -1: the request's counts)
	bluetooth    ports.BluetoothState // the stand-in's answer to a Bluetooth request
	awaitBlock   time.Duration        // how long AwaitPresent takes, unless its context ends first
	fetchWait    time.Duration        // the last Push's wait for the app's fetch answer
	reads        int
	closed       int
	scale        int64
	errno        int             // the display host's answer to a scene request
	hold         ports.SceneHold // what the scene requests and lock records left
	exited       bool
	nothingSeen  bool
	sceneBlock   bool // SetForeground waits for its context to end, then fails with it
	lockShown    bool // the lock record's "in the foreground before"
	kept         int  // the questions whose answer stays in the device's folder
}

func (d *fakeDevice) TimeScale() int64 { return max(d.scale, 1) }
func (d *fakeDevice) Session() ports.URLSession {
	return d.session
}
func (d *fakeDevice) Ask(ctx context.Context, verb, argument string, _ time.Duration, forget bool) (json.RawMessage, error) {
	if !forget {
		d.kept++
	}
	d.asked = append(d.asked, verb+" "+argument)
	if err := ctx.Err(); err != nil { // as the mailbox: a done context takes no lock and publishes nothing
		return nil, err
	}
	if d.askErr != nil {
		return nil, d.askErr
	}
	if verb == "window-context" && len(d.windows) > 0 {
		answer := d.windows[0]
		if len(d.windows) > 1 {
			d.windows = d.windows[1:]
		}
		return json.RawMessage(answer), nil
	}
	if next := d.inTurn[verb]; len(next) != 0 {
		d.inTurn[verb] = next[min(1, len(next)-1):]
		return json.RawMessage(next[0]), nil
	}
	return json.RawMessage(d.answers[verb]), nil
}
func (d *fakeDevice) SetForeground(ctx context.Context, foreground bool, _ time.Duration) (ports.SceneState, error) {
	d.scenes = append(d.scenes, foreground)
	if d.sceneBlock { // the request is out (published); its answer is waited for until the call is cut off
		<-ctx.Done()
		return ports.SceneState{}, ctx.Err()
	}
	if d.sceneErr != nil {
		return ports.SceneState{}, d.sceneErr
	}
	if d.errno == 0 {
		d.hold = ports.SceneHome
		if foreground {
			d.hold = ports.SceneShown
		}
	}
	return ports.SceneState{Foreground: foreground, Errno: d.errno}, nil
}
func (d *fakeDevice) Scene(context.Context) ports.SceneHold { return d.hold }
func (d *fakeDevice) MarkLocked(_ context.Context, shown bool) error {
	if d.lockErr != nil {
		return d.lockErr
	}
	if d.hold != ports.SceneHome {
		return errors.New("the app is not in the background")
	}
	d.hold, d.lockShown = ports.SceneLocked, shown
	return nil
}
func (d *fakeDevice) ClearLock(context.Context) (bool, error) {
	shown := d.hold == ports.SceneLocked && d.lockShown
	if d.hold == ports.SceneLocked {
		d.hold = ports.SceneHome
	}
	return shown, nil
}
func (d *fakeDevice) Push(ctx context.Context, bundle string, payload []byte, _, fetchWait time.Duration) (ports.PushState, error) {
	d.pushed, d.fetchWait = append(d.pushed, bundle+" "+string(payload)), fetchWait
	if err := ctx.Err(); err != nil {
		return ports.PushState{}, err
	}
	if d.pushErr != nil {
		return ports.PushState{}, d.pushErr
	}
	return d.push, nil
}
func (d *fakeDevice) Privacy(ctx context.Context, action, bundle, service string, _ time.Duration) (ports.PrivacyState, error) {
	d.privacies = append(d.privacies, action+" "+bundle+" "+service)
	if err := ctx.Err(); err != nil {
		return ports.PrivacyState{}, err
	}
	if d.privacyErr != nil {
		return ports.PrivacyState{}, d.privacyErr
	}
	return d.privacy, nil
}

func (d *fakeDevice) Face(ctx context.Context, word string, asked, _ time.Duration) (ports.FaceState, error) {
	d.faces = append(d.faces, word+" "+asked.String())
	if err := ctx.Err(); err != nil {
		return ports.FaceState{}, err
	}
	return d.face, d.faceErr
}

// fakeLocation is one Location request a fakeDevice took.
type fakeLocation struct {
	change string
	points []ports.Coordinate
	every  time.Duration
}

func (d *fakeDevice) Bluetooth(ctx context.Context, change string, body []byte, _ time.Duration) (ports.BluetoothState, error) {
	d.bluetoothes = append(d.bluetoothes, change+":"+string(body))
	if err := ctx.Err(); err != nil {
		return ports.BluetoothState{}, err
	}
	if d.bluetoothErr != nil {
		return ports.BluetoothState{}, d.bluetoothErr
	}
	return d.bluetooth, nil
}

func (d *fakeDevice) NetBook(context.Context) ([]byte, error)   { return d.netBook, nil }
func (d *fakeDevice) NetHits(context.Context) ([]uint32, error) { return d.netHits, nil }
func (d *fakeDevice) SetNetBook(_ context.Context, book []byte) error {
	d.netBook = book
	return nil
}

// fakeWaiting is the host's folder of fakes that wait for a start.
type fakeWaiting map[model.DeviceID][]byte

func (w fakeWaiting) Read(_ context.Context, device model.DeviceID) ([]byte, error) {
	return w[device], nil
}
func (w fakeWaiting) Write(_ context.Context, device model.DeviceID, book []byte) error {
	delete(w, device)
	if book != nil {
		w[device] = book
	}
	return nil
}

// SetCamera is Ask's "sensor-camera set CODE NAME", the picture's bytes kept as "EXT:bytes" in mediaSent.
func (d *fakeDevice) SetCamera(ctx context.Context, code string, picture *ports.MediaFile, wait time.Duration) (json.RawMessage, error) {
	name := "-"
	if picture != nil {
		if d.mediaErr != nil {
			return nil, d.mediaErr
		}
		body, err := io.ReadAll(picture.Body)
		if err != nil || int64(len(body)) != picture.Size {
			return nil, fmt.Errorf("short body: %w", err)
		}
		d.mediaSent = append(d.mediaSent, picture.Ext+":"+string(body))
		name = "01." + picture.Ext
	}
	return d.Ask(ctx, "sensor-camera", "set "+code+" "+name, wait, true)
}

func (d *fakeDevice) AddMedia(ctx context.Context, files []ports.MediaFile, _ time.Duration) (ports.MediaState, error) {
	state, counting := d.media, d.media.Photos < 0
	if counting {
		state.Photos = 0
	}
	for _, f := range files {
		body, err := io.ReadAll(f.Body)
		if err != nil || int64(len(body)) != f.Size {
			return ports.MediaState{}, fmt.Errorf("short body: %w", err)
		}
		d.mediaSent = append(d.mediaSent, f.Ext+":"+string(body))
		if counting {
			switch f.Ext {
			case "mov", "mp4":
				state.Videos++
			case "vcf":
				state.Contacts++
			default:
				state.Photos++
			}
		}
	}
	if err := ctx.Err(); err != nil {
		return ports.MediaState{}, err
	}
	return state, d.mediaErr
}
func (d *fakeDevice) Location(ctx context.Context, change string, points []ports.Coordinate, every, _ time.Duration) (ports.LocationState, error) {
	d.locations = append(d.locations, fakeLocation{change: change, points: points, every: every})
	if err := ctx.Err(); err != nil {
		return ports.LocationState{}, err
	}
	if d.locationErr != nil {
		return ports.LocationState{}, d.locationErr
	}
	state := d.location
	if state.Outcome == "done" && state.Points < 0 { // the host's count is the request's
		state.Points = len(points)
	}
	return state, nil
}
func (d *fakeDevice) Posture(ctx context.Context, posture lifecycle.Posture, _ time.Duration) (ports.PostureState, error) {
	d.postures = append(d.postures, posture)
	if err := ctx.Err(); err != nil {
		return ports.PostureState{}, err
	}
	return d.folded, d.foldErr
}
func (d *fakeDevice) ContinueActivity(ctx context.Context, bundle, link string, _ time.Duration) (ports.ActivityState, error) {
	d.activities = append(d.activities, bundle+" "+link)
	if err := ctx.Err(); err != nil {
		return ports.ActivityState{}, err
	}
	return d.activity, d.activityErr
}
func (d *fakeDevice) RetargetInput(ctx context.Context, contextID uint32) error {
	if err := ctx.Err(); err != nil { // the input lock is not waited for on a done context
		return err
	}
	d.retargeted = append(d.retargeted, contextID)
	return d.retargetErr
}
func (d *fakeDevice) Presented(context.Context) (ports.Presented, bool) {
	if d.nothingSeen || len(d.presented) == 0 {
		return ports.Presented{}, false
	}
	at := min(d.reads, len(d.presented)-1)
	d.reads++
	return d.presented[at], true
}
func (d *fakeDevice) AwaitPresent(ctx context.Context, _ uint64, wait time.Duration) error {
	if d.awaitBlock > 0 { // a frame wait that takes real time, cut off with its context
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(d.awaitBlock):
		}
	}
	if d.awaitErr != nil {
		return d.awaitErr
	}
	if d.clock != nil {
		d.clock.now = d.clock.now.Add(wait)
	}
	return nil
}
func (d *fakeDevice) PNG(context.Context) ([]byte, error)                  { return d.png, nil }
func (d *fakeDevice) ObservedOrigin(_ context.Context, origin string) bool { return d.observed[origin] }
func (d *fakeDevice) AppExited(context.Context) (bool, []byte)             { return d.exited, d.exit }
func (d *fakeDevice) Check(context.Context) error                          { return d.checkErr }
func (d *fakeDevice) Close()                                               { d.closed++ }

type fakeFacts struct {
	err   error
	admin map[string]struct{}
	own   []string
}

func (f *fakeFacts) AdminOrigins(context.Context) map[string]struct{} { return f.admin }
func (f *fakeFacts) OwnTailnet(context.Context) ([]string, error)     { return f.own, f.err }

type fakeBrowser struct {
	refusal         *BrowserRefusal
	next            string
	switched        []string
	lineage         [][]string // what each switch's context says Safari takes the place of
	provided, known bool
}

func (b *fakeBrowser) Provided(context.Context) (bool, bool) { return b.provided, b.known }
func (b *fakeBrowser) Switch(ctx context.Context, _ *service.Request, session *ports.URLSession) (string, *BrowserRefusal) {
	b.switched = append(b.switched, session.ID)
	b.lineage = append(b.lineage, service.ContinuedOf(ctx).Sessions)
	return b.next, b.refusal
}

// netRig is what the two verbs run against: the device the first open gets, the device a switch to Safari leaves up, the host's files.
type netRig struct {
	ctx       context.Context // the call's context (nil: the test's)
	stdin     io.Reader
	recorded  model.DeviceID                      // the device a recording runs of, for device posture
	claims    ports.AppClaims                     // the installed apps' recorded universal-link domains (nil: none kept)
	input     *os.File                            // the file the front sent with the call (an in-file argument)
	artifact  func(wire.Artifact, *os.File) error // captures out-file artifacts in tests
	first     *fakeDevice
	waiting   fakeWaiting // the fakes that wait for a start (made by newRig)
	second    *fakeDevice
	facts     *fakeFacts
	browser   *fakeBrowser
	clock     *fakeClock
	held      ports.DeviceConditions // the box's conditions, for device conditions
	down      ports.LogHost          // the records of a device that is not up: opening it finds no session
	inputs    []*os.File             // the files after input (a list of in-file arguments)
	types     []lifecycle.DeviceType // the kit's device profiles, for device posture
	openTakes time.Duration          // how far opening the device moves the clock
	opened    int
}

// conditionsRig is newRig with a stand-in for the box's conditions.
func conditionsRig(held ports.DeviceConditions) *netRig {
	rig := newRig(nil)
	rig.held = held
	return rig
}

func newRig(first *fakeDevice) *netRig {
	rig := &netRig{waiting: fakeWaiting{}, first: first, facts: &fakeFacts{}, browser: &fakeBrowser{provided: true, known: true}, clock: &fakeClock{now: time.Unix(1000, 0)}}
	if first != nil {
		first.clock = rig.clock
	}
	return rig
}

func (r *netRig) serve(t *testing.T, verb, args string) answer {
	t.Helper()
	stdout, stderr, code := r.run(t, verb, args, wire.OutputJSON)
	got := answer{stdout: stdout, code: code}
	if err := json.Unmarshal(bytes.TrimSpace([]byte(stdout)), &got.body); err != nil {
		t.Fatalf("%s %s answered %q (stderr %q): %v", verb, args, stdout, stderr, err)
	}
	return got
}

// serveHuman is serve with the human output a terminal gets: its stdout.
func (r *netRig) serveHuman(t *testing.T, verb, args string) string {
	t.Helper()
	stdout, _, _ := r.run(t, verb, args, wire.OutputHuman)
	return stdout
}

func (r *netRig) run(t *testing.T, verb, args string, output wire.OutputMode) (stdout, stderr string, code int) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, verb)([]byte(args))
	if err != nil {
		t.Fatalf("decode %s %s: %v", verb, args, err)
	}
	var out, errs bytes.Buffer
	call := &service.Request{Verb: wire.VerbName(verb), Args: decoded, Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: output,
		Commit: func() error { return nil }, Artifact: r.artifact, Device: "d1", Stdin: r.stdin}
	if r.input != nil {
		call.InputFile, call.InputKind = r.input, wire.FDInFile
	}
	for _, file := range r.inputs {
		call.Inputs = append(call.Inputs, service.Input{File: file, Kind: wire.FDInFile})
	}
	verbs := &Verbs{Clock: r.clock.Clock(), Probe: r.facts, Browser: r.browser, Claims: r.claims,
		Report: fakeReport{types: r.types}, Recorded: func(id model.DeviceID) bool { return id == r.recorded }, Conditions: r.held, Logs: r.down, Waiting: WaitingFakes(r.waiting),
		URL: func(context.Context, model.DeviceID) (ports.URLDevice, error) {
			r.opened++
			if r.down != nil {
				return nil, &ports.ReadError{Kind: ports.ReadNoSession}
			}
			r.clock.now = r.clock.now.Add(r.openTakes)
			if r.opened > 1 && r.second != nil {
				r.second.clock = r.clock
				return r.second, nil
			}
			return r.first, nil
		}}
	var handle service.Handler
	for _, native := range append(append(append(verbs.NetNatives(), verbs.DeviceToolNatives()...), verbs.ConditionNatives()...), verbs.profileNatives()...) {
		if native.Name == verb {
			handle = native.Handle
		}
	}
	ctx := r.ctx
	if ctx == nil {
		ctx = t.Context()
	}
	outcome, _ := handle(ctx, call)
	return out.String(), errs.String(), outcome.Code
}

func probeDevice() *fakeDevice {
	return &fakeDevice{observed: map[string]bool{"https://api.example.test": true},
		answers: map[string]string{"net-probe-origin-v1": `{"status":"done","dns":{"state":"ok","ms":1},"tcp":{"state":"ok","ms":4},"tls":{"state":"ok","ms":9},"http_status":200,"matched":true,"body_bytes":16}`}}
}

func TestNetProbeSendsOneReadOnlyRequestAndAnswersWithItsStages(t *testing.T) {
	t.Parallel()
	device := probeDevice()
	rig := newRig(device)
	got := rig.serve(t, "net", `{"action":"probe","url":"https://api.example.test/health?token=fake","contains":"healthy"}`)
	if !got.flag("ok") || got.code != 0 || got.str("origin") != "https://api.example.test" || got.str("trust") != "device-default" || got.str("cmd") != "net" {
		t.Fatalf("answer %s", got.stdout)
	}
	if len(device.asked) != 1 || !strings.HasPrefix(device.asked[0], "net-probe-origin-v1 ") {
		t.Fatalf("asked %v", device.asked)
	}
	var payload map[string]any
	_ = json.Unmarshal([]byte(strings.TrimPrefix(device.asked[0], "net-probe-origin-v1 ")), &payload)
	if payload["url"] != "https://api.example.test/health?token=fake" || payload["method"] != "GET" || payload["contains"] != "healthy" ||
		payload["allow_restricted"] != false || fmt.Sprint(payload["deny"]) != "[]" {
		t.Fatalf("payload %v", payload)
	}
	if strings.Contains(got.stdout, "token=fake") || strings.Contains(got.stdout, "healthy") {
		t.Fatalf("the answer repeats the URL's query or the text asked for: %s", got.stdout)
	}
	if !strings.Contains(got.stdout, `"tls":{"state":"ok","ms":9}`) || !strings.Contains(got.stdout, `"response_check":{"ok":true,"http_2xx":true,"contains_matched":true}`) {
		t.Fatalf("stages: %s", got.stdout)
	}
}

func TestNetProbeRefusesBeforeAnythingIsSent(t *testing.T) {
	t.Parallel()
	tailnet := "http://100.101.102.103:8443"
	for name, c := range map[string]struct {
		prep func(*netRig)
		args string
		want string
	}{
		"credentials":        {nil, `{"action":"probe","url":"https://u:p@api.example.test"}`, "without credentials"},
		"another scheme":     {nil, `{"action":"probe","url":"file:///tmp/foo"}`, "HTTP(S) URL"},
		"head and a body":    {nil, `{"action":"probe","url":"https://api.example.test","method":"HEAD","contains":"body"}`, "--contains needs a GET"},
		"empty contains":     {nil, `{"action":"probe","url":"https://api.example.test","contains":""}`, "--contains needs a GET"},
		"metadata":           {nil, `{"action":"probe","url":"http://169.254.169.254/latest"}`, "Cloud metadata"},
		"tailscale services": {nil, `{"action":"probe","url":"http://100.100.100.100/"}`, "Cloud metadata"},
		"loopback":           {nil, `{"action":"probe","url":"http://127.0.0.1:18081/health"}`, "administrator"},
		"a tailnet machine":  {nil, `{"action":"probe","url":"` + tailnet + `"}`, "administrator"},
		"a different tailnet line": {func(r *netRig) { r.facts.admin = map[string]struct{}{"http://100.101.102.104:8443": {}} },
			`{"action":"probe","url":"` + tailnet + `"}`, "administrator"},
		"never observed":      {func(r *netRig) { r.first.observed = nil }, `{"action":"probe","url":"https://api.example.test"}`, "observed on this device"},
		"the other scheme":    {nil, `{"action":"probe","url":"http://api.example.test/"}`, "observed on this device"},
		"the other port":      {nil, `{"action":"probe","url":"https://api.example.test:8443/"}`, "observed on this device"},
		"the box's own":       {func(r *netRig) { r.facts.own = []string{"100.101.102.103"} }, `{"action":"probe","url":"` + tailnet + `"}`, "never reaches this box's own"},
		"own, as one number":  {func(r *netRig) { r.facts.own = []string{"100.101.102.103"} }, `{"action":"probe","url":"http://1684366951:8443"}`, "never reaches this box's own"},
		"own, as mapped form": {func(r *netRig) { r.facts.own = []string{"100.101.102.103"} }, `{"action":"probe","url":"http://[::ffff:100.101.102.103]/"}`, "never reaches this box's own"},
	} {
		device := probeDevice()
		device.observed[tailnet] = true
		device.observed["http://127.0.0.1:18081"] = true
		device.observed["http://100.101.102.103:8443"] = true
		device.observed["http://[::ffff:6465:6667]"] = true
		device.observed["http://1684366951:8443"] = true
		rig := newRig(device)
		if c.prep != nil {
			c.prep(rig)
		}
		got := rig.serve(t, "net", c.args)
		if got.flag("ok") || got.code == 0 || !strings.Contains(got.str("message"), c.want) || len(device.asked) != 0 {
			t.Errorf("%s: answer %s (asked %v), want a refusal naming %q", name, got.stdout, device.asked, c.want)
		}
	}
}

// REVIEW-1794 N1: the box's own addresses that cannot be read refuse the probe; they never shorten the list the device refuses.
func TestNetProbeFailsClosedWhenTheBoxsOwnAddressesCannotBeRead(t *testing.T) {
	t.Parallel()
	device := probeDevice()
	rig := newRig(device)
	rig.facts.err = netprobe.ErrOwnAddresses
	got := rig.serve(t, "net", `{"action":"probe","url":"https://api.example.test"}`)
	if got.flag("ok") || got.str("error") != "tool-failed" || got.code != 21 || len(device.asked) != 0 {
		t.Fatalf("answer %s (asked %v)", got.stdout, device.asked)
	}
}

func TestNetProbeReachesATailnetMachineOnlyOnTheAdministratorsLine(t *testing.T) {
	t.Parallel()
	origin := "http://100.101.102.103:8443"
	device := probeDevice()
	device.observed[origin] = true
	rig := newRig(device)
	refused := rig.serve(t, "net", `{"action":"probe","url":"`+origin+`/health"}`)
	if refused.flag("ok") || !strings.Contains(refused.str("hint"), "add the line "+origin+" to /etc/frostline/probe-origins") || len(device.asked) != 0 {
		t.Fatalf("without the line: %s", refused.stdout)
	}
	rig.facts.admin = map[string]struct{}{origin: {}}
	rig.facts.own = []string{"100.99.98.97"}
	got := rig.serve(t, "net", `{"action":"probe","url":"`+origin+`/health"}`)
	if !got.flag("ok") || len(device.asked) != 1 || !strings.Contains(device.asked[0], `"allow_restricted":true`) || !strings.Contains(device.asked[0], `"deny":["100.99.98.97"]`) {
		t.Fatalf("with the line: %s asked %v", got.stdout, device.asked)
	}
	rig.facts.own = []string{"100.101.102.103"}
	device.asked = nil
	own := rig.serve(t, "net", `{"action":"probe","url":"`+origin+`/health"}`)
	if own.flag("ok") || len(device.asked) != 0 {
		t.Fatalf("the box's own address, even listed: %s", own.stdout)
	}
}

func TestNetProbeMapsTheDevicesAnswers(t *testing.T) {
	t.Parallel()
	for status, c := range map[string]struct{ kind, word string }{
		`{"status":"refused"}`: {"usage", "refused"}, `{"status":"invalid"}`: {"usage", "could not use"}, `{"status":"busy"}`: {"busy", "already running"},
		`{"status":"unknown verb"}`: {"unsupported", "did not complete"}, `not json`: {"unsupported", "did not complete"},
	} {
		device := probeDevice()
		device.answers["net-probe-origin-v1"] = status
		got := newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test"}`)
		if got.str("error") != c.kind || !strings.Contains(got.str("message"), c.word) {
			t.Errorf("%s: %s", status, got.stdout)
		}
	}
	// a refused address names the administrator's line, and a refusal is a usage problem, never an unsupported kit
	device := probeDevice()
	device.answers["net-probe-origin-v1"] = `{"status":"refused"}`
	got := newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test"}`)
	if !strings.Contains(got.str("hint"), "add the line https://api.example.test to /etc/frostline/probe-origins") || !strings.Contains(got.str("hint"), "100.100.100.0/24") {
		t.Fatalf("next: %s", got.stdout)
	}
}

func TestNetProbeCountsAMatchTheDeviceWritesAsOne(t *testing.T) {
	t.Parallel()
	for matched, ok := range map[string]bool{`1`: true, `true`: true, `0`: false, `false`: false, `null`: false, `"1"`: false} {
		device := probeDevice()
		device.answers["net-probe-origin-v1"] = `{"status":"done","http_status":200,"matched":` + matched + `}`
		got := newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test","contains":"healthy"}`)
		if got.flag("ok") != ok || (!ok && got.code != 21) || !strings.Contains(got.stdout, `"contains_matched":`+map[bool]string{true: "true", false: "false"}[ok]) {
			t.Errorf("matched %s: %s (exit %d)", matched, got.stdout, got.code)
		}
	}
}

func TestNetProbeKeepsATlsFailureAsEvidenceAndNeverTheRedirectTarget(t *testing.T) {
	t.Parallel()
	device := probeDevice()
	device.answers["net-probe-origin-v1"] = `{"status":"done","tls":{"state":"failed"},"error_code":-1203,"error_domain":"NSURLErrorDomain"}`
	got := newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test","method":"HEAD"}`)
	if got.flag("ok") || got.code != 21 || got.str("error") != "tool-failed" || !strings.Contains(got.stdout, `"tls":{"state":"failed"}`) ||
		!strings.Contains(got.stdout, `"http_status":null`) || !strings.Contains(got.stdout, `"error_code":-1203`) {
		t.Fatalf("answer %s", got.stdout)
	}
	device.answers["net-probe-origin-v1"] = `{"status":"done","http_status":302,"location":"http://169.254.169.254/"}`
	got = newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test"}`)
	if strings.Contains(got.stdout, "169.254") || !strings.Contains(got.stdout, `"http_status":302`) {
		t.Fatalf("a redirect: %s", got.stdout)
	}
}

func TestNetProbeWithNoSessionIsNoSession(t *testing.T) {
	t.Parallel()
	rig := newRig(nil)
	verbs := &Verbs{Clock: rig.clock.Clock(), URL: func(context.Context, model.DeviceID) (ports.URLDevice, error) {
		return nil, &ports.ReadError{Kind: ports.ReadNoSession}
	}}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "net")([]byte(`{"action":"probe","url":"not a url"}`))
	if err != nil {
		t.Fatal(err)
	}
	natives := verbs.NetNatives()
	if len(natives) < 2 {
		t.Fatal("the net verbs are not registered")
	}
	var out bytes.Buffer
	call := &service.Request{Verb: "net", Args: decoded, Stdout: &out, Stderr: &out, Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }}
	outcome, _ := natives[1].Handle(t.Context(), call)
	if outcome.Code != 3 || !strings.Contains(out.String(), `"error":"no-session"`) {
		t.Fatalf("a call with no device is no-session before its URL is judged: %d %s", outcome.Code, out.String())
	}
}

// ---- open-url ----

func appDevice() *fakeDevice {
	return &fakeDevice{session: ports.URLSession{ID: "s1", BundleID: "org.example.toy", Schemes: []string{"demo", "toy"}, Name: "Toy"},
		answers:   map[string]string{"open-url": `{"status":"ok","delivered":true}`},
		presented: []ports.Presented{{Count: 5, AtNS: 100}, {Count: 7, AtNS: 900}}, png: nil}
}

func TestOpenURLDeliversToTheAppAndAnswersWithTheFrameThatFollowed(t *testing.T) {
	t.Parallel()
	device := appDevice()
	device.png = shot(t)
	got := newRig(device).serve(t, "device open-url", `{"url":"toy://fixture/list"}`)
	if !got.flag("ok") || !got.flag("delivered") || got.str("scheme") != "toy" || got.code != 0 {
		t.Fatalf("answer %s", got.stdout)
	}
	var frame struct {
		PNG string `json:"png_b64"`
	}
	_ = json.Unmarshal(got.body["frame"], &frame)
	if device.asked[0] != "open-url toy://fixture/list" || !strings.Contains(string(got.body["frame"]), `"present_count":7`) ||
		!strings.Contains(string(got.body["frame"]), `"skipped":1`) || !strings.Contains(string(got.body["frame"]), `"w":402,"h":874`) || frame.PNG != "" {
		t.Fatalf("frame %s asked %v", got.body["frame"], device.asked)
	}
	device = appDevice()
	device.png = shot(t)
	inline := newRig(device).serve(t, "device open-url", `{"url":"toy://fixture/list","inline_png":true}`)
	_ = json.Unmarshal(inline.body["frame"], &frame)
	if frame.PNG == "" {
		t.Fatalf("no inline png: %s", inline.stdout)
	}
	device = appDevice()
	device.png = append(shot(t), make([]byte, inlinePNGLimit+1)...) // a png that decodes its header and is over the limit
	big := newRig(device).serve(t, "device open-url", `{"url":"toy://x","inline_png":true}`)
	if !strings.Contains(string(big.body["frame"]), `"png_omitted":"size-limit"`) {
		t.Fatalf("an oversized png: %s", big.stdout)
	}
}

// The system switches to the app that opens a link: a link after `device home` lands on a screen somebody sees.
func TestOpenURLBringsTheAppToTheFront(t *testing.T) {
	t.Parallel()
	home := func() *fakeDevice {
		device := appDevice()
		device.png, device.hold = shot(t), ports.SceneHome
		device.answers["window-context"] = `{"status":"ok","context":3939755087}`
		device.presented = []ports.Presented{{Count: 5}, {Count: 6}, {Count: 6}, {Count: 8}} // around the return, then around the link
		return device
	}
	device := home()
	got := newRig(device).serve(t, "device open-url", `{"url":"toy://fixture/list"}`)
	if !got.flag("ok") || !got.flag("foreground") || !slices.Equal(device.scenes, []bool{true}) || !slices.Equal(device.retargeted, []uint32{3939755087}) ||
		!slices.Equal(device.asked, []string{"window-context ", "open-url toy://fixture/list"}) || !strings.Contains(string(got.body["frame"]), `"present_count":8`) {
		t.Fatalf("%s: scenes %v, asked %v, retargeted %v", got.stdout, device.scenes, device.asked, device.retargeted)
	}
	device = home() // a link the app does not take moves nothing
	if got = newRig(device).serve(t, "device open-url", `{"url":"other://x"}`); got.flag("ok") || len(device.scenes) != 0 {
		t.Fatalf("%s: scenes %v", got.stdout, device.scenes)
	}
	device = home() // the display host refuses: the link is not sent behind the home screen
	device.errno = 11
	if got = newRig(device).serve(t, "device open-url", `{"url":"toy://x"}`); got.flag("ok") || string(got.body["delivered"]) != "false" || len(device.asked) != 0 {
		t.Fatalf("%s: asked %v", got.stdout, device.asked)
	}
	device = universalDevice(t) // a universal link goes the same way
	device.hold = ports.SceneHome
	device.answers["window-context"] = `{"status":"ok","context":3939755087}`
	if got = newRig(device).serve(t, "device open-url", `{"url":"https://example.test/a"}`); !got.flag("ok") || !got.flag("universal_link") || !got.flag("foreground") ||
		!slices.Equal(device.scenes, []bool{true}) || len(device.activities) != 1 {
		t.Fatalf("%s: scenes %v, activities %v", got.stdout, device.scenes, device.activities)
	}
	for _, hold := range []ports.SceneHold{ports.SceneShown, ports.SceneLocked} {
		device = home()
		device.hold = hold
		if got = newRig(device).serve(t, "device open-url", `{"url":"toy://x"}`); !got.flag("ok") || got.flag("foreground") || len(device.scenes) != 0 {
			t.Fatalf("hold %v: %s: scenes %v", hold, got.stdout, device.scenes)
		}
	}
}

func TestOpenURLRefusesWhatTheAppDoesNotTakeBeforeSendingAnything(t *testing.T) {
	t.Parallel()
	for url, want := range map[string]string{"other://x": "does not register", "nothing": "scheme and no literal whitespace", "toy:": "scheme and no literal whitespace",
		"toy://has space": "scheme and no literal whitespace"} {
		device := appDevice()
		got := newRig(device).serve(t, "device open-url", `{"url":`+string(mustJSON(url))+`}`)
		if got.flag("ok") || got.code != 2 || !strings.Contains(got.str("message"), want) || string(got.body["delivered"]) != "false" || len(device.asked) != 0 {
			t.Errorf("%q: %s (asked %v)", url, got.stdout, device.asked)
		}
	}
	device := appDevice()
	got := newRig(device).serve(t, "device open-url", `{"url":"other://x"}`)
	if !strings.Contains(string(got.body["url_schemes"]), `["demo","toy"]`) {
		t.Fatalf("the refusal says what the app registers: %s", got.stdout)
	}
}

func mustJSON(v any) json.RawMessage { out, _ := json.Marshal(v); return out }

func TestOpenURLADeclinedOrUnacknowledgedURLIsNotADelivery(t *testing.T) {
	t.Parallel()
	for answer, c := range map[string]struct{ message, delivered, next string }{
		`{"status":"ok","delivered":false}`: {"UIKit declined the URL.", "false", "frostline --device d1 status"},
		`{"status":"ok"}`:                   {"did not acknowledge", "null", "frostline version"},
		`{"status":"error"}`:                {"did not acknowledge", "null", "frostline version"},
	} {
		device := appDevice()
		device.answers["open-url"] = answer
		got := newRig(device).serve(t, "device open-url", `{"url":"toy://x"}`)
		if got.flag("ok") || got.str("error") != "unsupported" || got.code != 12 || !strings.Contains(got.str("message"), c.message) ||
			string(got.body["delivered"]) != c.delivered || !strings.Contains(got.str("next"), c.next) {
			t.Errorf("%s: %s", answer, got.stdout)
		}
	}
	device := appDevice()
	device.askErr = &ports.ReadError{Kind: ports.ReadStalled, State: "no-pickup", WaitedMS: 12000}
	got := newRig(device).serve(t, "device open-url", `{"url":"toy://x"}`)
	if got.str("error") != "timeout" || string(got.body["delivered"]) != "null" {
		t.Fatalf("an observer that does not answer leaves delivery unknown: %s", got.stdout)
	}
}

func TestOpenURLAnAcceptedURLWithNoFrameIsASuccessUnlessTheAppDied(t *testing.T) {
	t.Parallel()
	device := appDevice()
	device.presented = []ports.Presented{{Count: 5, AtNS: 100}}
	rig := newRig(device)
	got := rig.serve(t, "device open-url", `{"url":"toy://x","wait":"0.5"}`)
	if !got.flag("ok") || string(got.body["frame"]) != "null" || got.str("next") != "frostline --device d1 look --out frostline-screen.png" {
		t.Fatalf("no new frame: %s", got.stdout)
	}
	if waited := rig.clock.now.Sub(time.Unix(1000, 0)); waited < 500*time.Millisecond {
		t.Fatalf("waited %s, want the 0.5 s asked for", waited)
	}
	device.exited = true
	dead := newRig(device).serve(t, "device open-url", `{"url":"toy://x","wait":"0.2"}`)
	if dead.flag("ok") || dead.str("error") != "gone" || dead.code != 6 || !strings.Contains(dead.str("message"), "Toy is not running") {
		t.Fatalf("an app that died on the link: %s", dead.stdout)
	}
	// density-5 (REPRO cv-openlink-exit): an abort the supervisor recorded is the message, in frostline_errors.app_gone's words
	reason := "libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError"
	device.exit = []byte(`{"abort_reason":"` + reason + `"}`)
	aborted := newRig(device).serve(t, "device open-url", `{"url":"toy://x","wait":"0.2"}`)
	if !strings.HasPrefix(aborted.str("message"), "Toy is not running: its log says it aborted: \"libc++abi: terminating due to uncaught exception of type "+
		"facebook::jsi::JSError\" (run record ") || aborted.str("abort_reason") != reason || aborted.code != 6 {
		t.Fatalf("an app that aborted on the link: %s", aborted.stdout)
	}
}

// SEC-2608 F4: open-url's gone answer is frostline_errors.app_gone's, word for word: the shared table Python's test_error_texts reads too.
func TestAnOpenURLGoneAnswerSaysWhatPythonSays(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile("../../../domain/observe/testdata/aborted-texts.json")
	if err != nil {
		t.Fatal(err)
	}
	var table struct {
		Messages []struct{ Site, App, Run, Reason, Want string } `json:"messages"`
	}
	if err := json.Unmarshal(raw, &table); err != nil {
		t.Fatal(err)
	}
	n := 0
	for _, m := range table.Messages {
		if m.Site != "not-running" {
			continue
		}
		n++
		record, err := json.Marshal(map[string]any{"abort_reason": m.Reason})
		if err != nil {
			t.Fatal(err)
		}
		if got := urlAppGone(&ports.URLSession{Name: m.App, Run: m.Run}, record).Message; got != m.Want {
			t.Errorf("%+v: %q", m, got)
		}
	}
	if n == 0 {
		t.Fatal("no not-running rows in aborted-texts.json")
	}
}

func TestOpenURLChecksWaitBeforeItOpensAnything(t *testing.T) {
	t.Parallel()
	for _, wait := range []string{"0.05", "21", "1m", "abc"} {
		device := appDevice()
		got := newRig(device).serve(t, "device open-url", `{"url":"toy://x","wait":"`+wait+`"}`)
		if got.flag("ok") || got.code != 2 || len(device.asked) != 0 {
			t.Errorf("--wait %s: %s", wait, got.stdout)
		}
	}
	scaled := appDevice()
	scaled.scale = 16
	got := newRig(scaled).serve(t, "device open-url", `{"url":"toy://x","wait":"wall:1s"}`)
	if got.flag("ok") || !strings.Contains(got.str("message"), "time scale 16") {
		t.Fatalf("a wait below the range in app time: %s", got.stdout)
	}
}

func TestOpenURLAWebLinkStaysInASafariWebKitAndReloadsWithoutWaiting(t *testing.T) {
	t.Parallel()
	device := appDevice()
	device.session = ports.URLSession{ID: "s1", BundleID: safariBundle, WebPages: true, Schemes: []string{}}
	device.presented = []ports.Presented{{Count: 5, AtNS: 100}}
	device.png = shot(t)
	rig := newRig(device)
	got := rig.serve(t, "device open-url", `{"url":"https://example.test/page"}`)
	if !got.flag("ok") || got.str("scheme") != "https" || len(rig.browser.switched) != 0 || !strings.Contains(string(got.body["frame"]), `"present_count":5`) {
		t.Fatalf("answer %s (switched %v)", got.stdout, rig.browser.switched)
	}
	if waited := rig.clock.now.Sub(time.Unix(1000, 0)); waited != 0 {
		t.Fatalf("a web reload waited %s", waited)
	}
}

// A Safari that cannot load a page (`up safari --variant nowebkit`, or one that an older Frostline started) is started anew for a link.
func TestOpenURLAWebLinkStartsASafariThatLoadsNoPagesAnew(t *testing.T) {
	t.Parallel()
	blank := appDevice()
	blank.session = ports.URLSession{ID: "s1", BundleID: safariBundle, Schemes: []string{}}
	safari := &fakeDevice{session: ports.URLSession{ID: "s2", BundleID: safariBundle, WebPages: true, Schemes: []string{}},
		answers: map[string]string{"open-url": `{"status":"ok","delivered":true}`}, presented: []ports.Presented{{Count: 1, AtNS: 5}, {Count: 3, AtNS: 9}}, png: shot(t)}
	rig := newRig(blank)
	rig.second, rig.browser.next = safari, "s2"
	got := rig.serve(t, "device open-url", `{"url":"https://example.test/page"}`)
	if !got.flag("ok") || !slices.Equal(rig.browser.switched, []string{"s1"}) || len(blank.asked) != 0 || !slices.Equal(safari.asked, []string{"open-url https://example.test/page"}) {
		t.Fatalf("answer %s (switched %v, before %v, after %v)", got.stdout, rig.browser.switched, blank.asked, safari.asked)
	}
	// another app that has a web view is no browser: the link goes to Safari
	toy := appDevice()
	toy.session.WebPages = true
	rig = newRig(toy)
	rig.second, rig.browser.next = safari, "s2"
	if got = rig.serve(t, "device open-url", `{"url":"https://example.test/page"}`); !got.flag("ok") || len(rig.browser.switched) != 1 {
		t.Fatalf("an app with a web view: %s (switched %v)", got.stdout, rig.browser.switched)
	}
}

func TestOpenURLAWebLinkMovesToSafariWhenTheAppTakesNone(t *testing.T) {
	t.Parallel()
	toy := appDevice()
	toy.session.Lineage = []string{"s0"} // a relaunch's launch: it took s0's place
	safari := &fakeDevice{session: ports.URLSession{ID: "s2", BundleID: safariBundle, WebPages: true, Schemes: []string{}},
		answers: map[string]string{"open-url": `{"status":"ok","delivered":true}`}, presented: []ports.Presented{{Count: 1, AtNS: 5}, {Count: 3, AtNS: 9}}, png: shot(t)}
	rig := newRig(toy)
	rig.second, rig.browser.next = safari, "s2"
	got := rig.serve(t, "device open-url", `{"url":"https://example.test/page"}`)
	if !got.flag("ok") || len(rig.browser.switched) != 1 || rig.browser.switched[0] != "s1" || !slices.Equal(toy.asked, []string{"applinks "}) || len(safari.asked) != 1 || toy.closed == 0 {
		t.Fatalf("answer %s (switched %v, toy %v, safari %v)", got.stdout, rig.browser.switched, toy.asked, safari.asked)
	}
	if !slices.Equal(rig.browser.lineage[0], []string{"s1", "s0"}) { // the caller's `down --session s1` (or s0) stops Safari
		t.Fatalf("Safari's up takes the place of %v", rig.browser.lineage[0])
	}
	// an app that registers the scheme keeps the link
	toy2 := appDevice()
	toy2.session.Schemes = []string{"https", "toy"}
	rig2 := newRig(toy2)
	if got = rig2.serve(t, "device open-url", `{"url":"https://example.test/page"}`); !got.flag("ok") || len(rig2.browser.switched) != 0 || !slices.Equal(toy2.asked, []string{"applinks ", "open-url https://example.test/page"}) {
		t.Fatalf("an app that takes https: %s", got.stdout)
	}
}

func TestOpenURLASafariThatCannotBeStartedLeavesTheAppAlone(t *testing.T) {
	t.Parallel()
	toy := appDevice()
	rig := newRig(toy)
	rig.browser.provided = false
	got := rig.serve(t, "device open-url", `{"url":"https://example.test/"}`)
	if got.flag("ok") || got.str("error") != "unsupported" || !strings.Contains(got.str("message"), "does not provide Safari") || string(got.body["delivered"]) != "false" || len(rig.browser.switched) != 0 {
		t.Fatalf("no Safari in the runtime: %s", got.stdout)
	}
	rig = newRig(toy)
	rig.browser.refusal = &BrowserRefusal{Stopped: true}
	if got = rig.serve(t, "device open-url", `{"url":"https://example.test/"}`); got.str("error") != "busy" || got.code != 4 || !strings.Contains(got.str("message"), "foreground app changed") {
		t.Fatalf("a racing foreground switch: %s", got.stdout)
	}
	rig = newRig(toy)
	rig.browser.refusal = &BrowserRefusal{Class: "launch-failed", Message: "Safari did not boot"}
	if got = rig.serve(t, "device open-url", `{"url":"https://example.test/"}`); got.str("error") != "launch-failed" || got.str("message") != "Safari did not boot" || string(got.body["delivered"]) != "false" {
		t.Fatalf("a Safari that did not start: %s", got.stdout)
	}
	rig = newRig(toy)
	rig.second, rig.browser.next = &fakeDevice{session: ports.URLSession{ID: "someone-else", BundleID: "org.example.other"}}, "s2"
	if got = rig.serve(t, "device open-url", `{"url":"https://example.test/"}`); got.str("error") != "busy" {
		t.Fatalf("another session up after the start: %s", got.stdout)
	}
}

var _ = errors.New

// REVIEW net/open-url B1: a JSON caller reaches the core without the client's argparse, so the core holds --method to GET and HEAD.
func TestNetProbeSendsOnlyGetOrHead(t *testing.T) {
	t.Parallel()
	for _, method := range []string{"POST", "DELETE", "get", "GET\\r\\nX-Evil: 1", ""} {
		device := probeDevice()
		got := newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test/x","method":`+string(mustJSON(method))+`}`)
		if got.flag("ok") || got.code != 2 || !strings.Contains(got.str("message"), "invalid choice") || len(device.asked) != 0 {
			t.Errorf("method %q: %s (asked %v)", method, got.stdout, device.asked)
		}
	}
	device := probeDevice()
	if got := newRig(device).serve(t, "net", `{"action":"probe","url":"https://api.example.test/x","method":"HEAD"}`); !got.flag("ok") || got.str("method") != "HEAD" {
		t.Fatalf("HEAD: %s", got.stdout)
	}
}

// REVIEW open-url I1: a failed Safari start exits with the class's own code, as the Python launch did.
func TestExitCodesOfAFailedStartAreThePythonOnes(t *testing.T) {
	t.Parallel()
	for kind, want := range map[string]int{"launch-failed": 8, "disk": 9, "verify": 10, "full": 4, "busy": 4, "no-first-frame": 12, "unsupported": 12, "internal": 22, "tool-failed": 21,
		"usage": 2, "gone": 6, "timeout": 5, "mystery": 1} {
		if got := service.ExitFor(service.Class(kind)); got != want {
			t.Errorf("exit of %s = %d, want %d", kind, got, want)
		}
	}
	toy := appDevice()
	rig := newRig(toy)
	rig.browser.refusal = &BrowserRefusal{Class: "launch-failed", Message: "Safari did not boot"}
	if got := rig.serve(t, "device open-url", `{"url":"https://example.test/"}`); got.code != 8 {
		t.Fatalf("a Safari that did not start exits %d: %s", got.code, got.stdout)
	}
}

// REVIEW open-url N2: only a link Python's web_url accepts takes the app down for Safari.
func TestOnlyAWellFormedWebLinkIsAWebLink(t *testing.T) {
	t.Parallel()
	for url, web := range map[string]bool{"https://example.test/": true, "http://u:p@example.test:8080/x": true, "https://[::1]:8443/": true, "http://[2001:db8::1]/": true,
		"http://[zzz]/": false, "http://]a[/": false, "http://[1.2.3.4]/": false, "http://a]b/": false, "http:///x": false, "http://host:0/": false, "http://host:65536/": false,
		"http://host:+80/": false, "https:example.test": false, "toy://x": false, "http://[::1/": false, "http://[::1]x/": false} {
		if got := isWebURL(url); got != web {
			t.Errorf("isWebURL(%q) = %v, want %v", url, got, web)
		}
	}
}
