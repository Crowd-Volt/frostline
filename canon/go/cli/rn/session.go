package rn

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/internal/lockwait"
	"frostline/internal/metrolog"
	"frostline/internal/sampler"
)

const (
	upDeadline     = 1500 * time.Second // outlasts every bounded step of a detached `up`: prewarm, forwards, launch, ready label
	adapterDeadine = 540 * time.Second
	reapWait       = 60 * time.Second
	maxSocketPath  = 100 // a Unix socket address holds 104 bytes on macOS, 108 on Linux
)

// lockWait is how long a new session waits for the keeper of one that `down` just ended (a variable so a test can shorten it).
var lockWait = 15 * time.Second

// Options are the resolved arguments of `rn up`.
type Options struct {
	expo         *expoProject // the project to open in Expo Go; nil for an app of the caller's own
	fetched      *expoGo      // the Expo Go this call fetched
	warning      string       // what the check of the project's packages found, though it opens
	App          string
	Host         string
	WaitFor      string
	ConfigPath   string
	Project      string // the Expo project whose Metro this session starts, when none answers
	AppArgs      []string
	UpOptions    []string
	Forward      []int
	Port         int
	Minutes      int
	PrewarmLimit time.Duration
	Queue        int           // how many seconds to wait in line for the machine (0: not at all)
	LabelWait    time.Duration // how long WaitFor may take to come at the most, as the caller said (0: they did not)
	Attach       bool
	Keeper       bool
	picked       bool // the caller named no app: App is the project's Expo Go
	RunningMetro bool // use a Metro that runs, start no program of the project's: an agent's rn tool
}

// IO is where a call reads and writes.
type IO struct {
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
}

// Env is one `frostline rn` call: how to call the front, for which device and context, and where this machine keeps state.
type Env struct {
	Getenv  func(string) string
	IO      IO
	Cwd     string
	Home    string
	Device  string
	Context string
	CLI     CLI
	JSON    bool
	Step    bool // the call is the hidden step _rn-adapter: only it may name the adapter
	// AgentShell says that the command comes from a shell of an agent (cli/agentshell, the rule that says ends_with_session too).
	AgentShell bool
}

func (e *Env) getenv(name string) string {
	if e.Getenv != nil {
		return e.Getenv(name)
	}
	return os.Getenv(name)
}

// session is a running `rn up`: the front, its forwards and the control socket.
type session struct {
	env      *Env
	opts     *Options
	front    *Front
	answer   func(map[string]any, bool)
	dir      string
	run      string
	id       string
	metroLog string
	forward  []sessionForward
	mu       sync.Mutex
	started  bool // the device's `up` was sent: a failure after it leaves the device up
}

type sessionForward struct {
	fwd  *Forward
	role string
	addr string
	port int
}

func privateDirectory(path string, parent bool) (string, error) {
	if err := os.Mkdir(path, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return "", fmt.Errorf("rn: %w", err)
	}
	info, err := os.Lstat(path)
	if err != nil {
		return "", fmt.Errorf("rn: %w", err)
	}
	bad := os.FileMode(0o077)
	if parent {
		bad = 0o022
	}
	if !info.IsDir() || !ownedByCaller(info) || info.Mode().Perm()&bad != 0 {
		return "", errors.New("the RN state directory must be owned and secured by your Unix account")
	}
	return path, nil
}

// accountState is the account's own state folder.
func (e *Env) accountState() string {
	if state := e.getenv("XDG_STATE_HOME"); state != "" {
		return state
	}
	return filepath.Join(e.Home, ".local", "state")
}

// stateDirectory is this context's and device's private RN state folder.
func (e *Env) stateDirectory() (string, error) {
	state := e.accountState()
	if err := os.MkdirAll(state, 0o700); err != nil {
		return "", fmt.Errorf("rn: %w", err)
	}
	base, err := privateDirectory(filepath.Join(state, "frostline"), true)
	if err != nil {
		return "", err
	}
	if base, err = privateDirectory(filepath.Join(base, "rn"), false); err != nil {
		return "", err
	}
	return privateDirectory(filepath.Join(base, e.stateName()), false)
}

// stateName is the name of that folder.
func (e *Env) stateName() string {
	scope := e.CLI.Getenv("FROSTLINE_CONTEXT")
	if scope == "" {
		scope = e.CLI.Getenv("FROSTLINE_HOST")
	}
	device := e.Device
	if device == "" {
		device = "default"
	}
	sum := sha256.Sum256([]byte(scope + ":" + device))
	return hex.EncodeToString(sum[:])[:12]
}

func ok(answer map[string]any) bool {
	value, _ := answer["ok"].(bool)
	return value
}

func text(answer map[string]any, key string) string {
	value, _ := answer[key].(string)
	return value
}

// warn adds a sentence to an answer's warning.
func warn(answer map[string]any, sentence string) {
	if before := text(answer, "warning"); before != "" {
		sentence = before + ". " + sentence
	}
	answer["warning"] = sentence
}

func printJSON(w io.Writer, value any) {
	data, _ := json.Marshal(value)
	_, _ = w.Write(append(data, '\n'))
}

func failure(w io.Writer, err error) int { return new(Env).refuse(w, nil, err) }

// refuse answers a call that ends before a session starts; o is what an rn up was asked for, nil for another call.
func (e *Env) refuse(w io.Writer, o *Options, err error) int {
	answer := map[string]any{"ok": false, "error": "rn", "message": err.Error()}
	var hinted *nextError
	if errors.As(err, &hinted) {
		sayNext(answer, hinted.in(e, o))
		if hinted.kind != "" {
			answer["error"] = hinted.kind
		}
	}
	printJSON(w, answer)
	return 1
}

var appURLRx = lazyre.New(`(?i)(?:^|=)[a-z][a-z0-9+.-]*://([^/?#]*)(\S*)`)

// appArgs are the launch arguments that point the app at this front and silence the dev menu.
func appArgs(address string, caller []string) ([]string, error) {
	for _, arg := range caller {
		if m := appURLRx.FindStringSubmatch(arg); len(m) == 3 && (strings.Contains(m[1], "@") || strings.ContainsAny(m[2], "?#")) {
			return nil, errors.New("app arguments may not carry URL userinfo, a query or a fragment")
		}
	}
	opts := []string{"-RCT_jsLocation", address, "--initialUrl", "http://" + address, "-EXDevMenuIsOnboardingFinished", "YES",
		"-EXDevMenuShowsAtLaunch", "NO", "-EXDevMenuDisableAutoLaunch", "YES", "-EXDevMenuShowFloatingActionButton", "NO"}
	out := make([]string, 0, len(opts)+len(caller))
	for _, arg := range append(opts, caller...) {
		out = append(out, "--app-arg="+arg)
	}
	return out, nil
}

// ValidUpOptions checks the plain `frostline up` options a project adapter passes through.
func ValidUpOptions(words []string) error {
	for _, word := range words {
		name, _, _ := strings.Cut(word, "=")
		if !plainOption(word) || name == "--app-arg" || name == "--secrets" || name == "--secret-arg" || name == "--json" {
			return fmt.Errorf("not a plain up option: %.40s", name)
		}
	}
	return nil
}

func plainOption(word string) bool {
	name, _, _ := strings.Cut(word, "=")
	if len(name) < 3 || name[:2] != "--" || name[2] < 'a' || name[2] > 'z' {
		return false
	}
	for _, c := range name[3:] {
		if (c < 'a' || c > 'z') && (c < '0' || c > '9') && c != '-' {
			return false
		}
	}
	return true
}

func (e *Env) humanSummary(result map[string]any) {
	rows, _ := result["forwards"].([]any)
	if !ok(result) || len(rows) == 0 || !e.forPeople() {
		return
	}
	name := text(result, "session")
	if name == "" {
		name = "(unnamed)"
	}
	lines := []string{fmt.Sprintf("RN session %s is ready.", name)}
	for _, raw := range rows {
		row, _ := raw.(map[string]any)
		lines = append(lines, fmt.Sprintf("  %-7s %s on this machine; the device uses %s", text(row, "role"), text(row, "local"), text(row, "device")))
	}
	if log := text(result, "metro_log"); log != "" {
		lines = append(lines, "Edit a file and save it: the phone shows it. Metro's output: "+log)
	}
	if broken, _ := result["js_error"].(*metrolog.Error); broken != nil {
		lines = append(lines, strings.TrimSpace("The app has a JavaScript error: "+broken.Message+" "+broken.At))
	}
	if other, _ := result["unsure_js_error"].(*metrolog.Unsure); other != nil {
		lines = append(lines, "Metro's log has a JavaScript error: "+other.Message+" ("+other.Why+")")
	}
	if warning := text(result, "warning"); warning != "" {
		lines = append(lines, "Warning: "+warning)
	}
	if goes := text(result, "ends_with_session"); goes != "" { // what the box's `up` says of a phone that an agent's shell starts without a name
		lines = append(lines, "Session: "+goes)
	}
	what, stop := "Stop it and its forwards: ", "down"
	if text(result, "metro_log") != "" {
		what, stop = "Stop the phone and Metro: ", "rn down"
	}
	if e.Device != "" {
		stop = "--device " + e.Device + " " + stop
	}
	lines = append(lines, what+"frostline "+stop)
	_, _ = fmt.Fprintln(e.IO.Stderr, strings.Join(lines, "\n"))
}

type backendFailure struct {
	Role string `json:"role"`
	Why  string `json:"why"`
	Port int    `json:"port"`
}

// preflight checks that every declared port answers on this machine before the device or its forwards are touched.
func (s *session) preflight(ctx context.Context, o *Options) []backendFailure {
	var failures []backendFailure
	if up := s.front.CheckUpstream(); !up.Answering {
		why := up.Error
		if why == "" {
			why = "the packager did not answer"
		}
		failures = append(failures, backendFailure{Port: o.Port, Role: "metro", Why: s.metroHint(ctx, o, why)})
	}
	for _, port := range o.Forward {
		conn, err := backendConnect(ctx, port, 3*time.Second)
		if err == nil {
			_ = conn.Close()
			continue
		}
		why := fmt.Sprintf("nothing accepts a connection on 127.0.0.1:%d (%v)", port, errors.Unwrap(err))
		if errors.Is(err, errBackendOwner) {
			why = fmt.Sprintf("on 127.0.0.1:%d %v", port, err)
		} else if c, derr := dialTimeout(ctx, "tcp", net.JoinHostPort("::1", strconv.Itoa(port)), time.Second); derr == nil {
			_ = c.Close()
			why += fmt.Sprintf("; something listens on [::1]:%d, so make it listen on 127.0.0.1", port)
		}
		failures = append(failures, backendFailure{Port: port, Role: "backend", Why: why})
	}
	return failures
}

// metroHint says what to do when Metro does not answer on this machine's loopback. rn up looks for Metro on the machine it
// runs on, which is the laptop with a context and the box itself without one; and Metro's own default (`--host localhost`)
// can bind only [::1], which this front does not use.
func (s *session) metroHint(ctx context.Context, o *Options, why string) string {
	text := fmt.Sprintf("%s; start your packager on %s first (Frostline never starts Metro)", why, s.front.UpstreamName())
	if c, err := dialTimeout(ctx, "tcp", net.JoinHostPort("::1", strconv.Itoa(o.Port)), time.Second); err == nil {
		_ = c.Close()
		return fmt.Sprintf("%s. Something listens on [::1]:%d, so Metro is bound to IPv6 only: stop it and start it with: %s "+
			"(a bare React Native app: npx react-native start --host 127.0.0.1 --port %d)", why, o.Port, metroLine("--dev-client", o.Port), o.Port)
	}
	if s.env.Context == "" {
		text += ". This machine is the box that runs the device: to use a Metro on your laptop, run frostline rn up on the laptop " +
			"(run the install line your admin gave you there once), where the packager runs"
	}
	return text
}

// held5353 is how a device launch refuses a UDP 5353 listener of the caller's own user (canon/stack/runner/run.sh).
const held5353 = "UDP/5353 still held by this user"

// bonjourNext turns that refusal into its fix. Expo's Metro advertises itself over Bonjour on UDP 5353 unless
// EXPO_UNSTABLE_BONJOUR=0; where devices run as the caller's own user, a device cannot start beside it. MEASURED 2026-12-18
// on a lab VM, Expo SDK 58: rn up failed with this message and the box's own next step (frostline report).
func bonjourNext(result map[string]any, opt string, port int) {
	if msg, _ := result["message"].(string); !ok(result) && strings.Contains(msg, held5353) {
		sayNext(result, nextstep.Said{})
		result["next"] = anew().Hint("your packager holds UDP 5353 for Bonjour (Expo's Metro does by default): stop it first, and start it with: " + metroLine(opt, port))
	}
}

// lockSession takes the one-session-per-device lock. The keeper of a session that `down` just ended may need a moment.
func (s *session) lockSession(ctx context.Context) (*os.File, error) {
	file, err := os.OpenFile(filepath.Join(s.dir, "lock"), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- inside the private state folder
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	if err = syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err == nil { // #nosec G115 -- a descriptor number
		return file, nil
	}
	busy := &nextError{msg: "an RN session is already active for this device",
		next: nextstep.Frostline("rn", "status").Hint("it describes that session; when it is yours, rn down ends it")}
	if status, serr := s.deviceStatus(ctx); serr == nil { // the spare of a `down` that starts now is nobody's session
		if inUse(status) {
			_ = file.Close()
			return nil, busy
		}
	}
	if err = lockwait.Within(ctx, file, syscall.LOCK_EX, lockWait); err != nil { // woken by the holder letting go, for at most lockWait
		_ = file.Close()
		return nil, busy
	}
	return file, nil
}

// nextError is a failure with its own next step: ours, or the box's (said), for a forward it did not start.
type nextError struct {
	msg  string
	kind string // the answer's error word, "rn" when it has none
	said nextstep.Said
	next nextstep.Step
}

func (e *nextError) Error() string { return e.msg }

// in is the next step in the answer to a call; o is nil for one that was no rn up.
func (e *nextError) in(env *Env, o *Options) nextstep.Said {
	if !e.said.IsZero() {
		return e.said
	}
	return env.said(o, e.next)
}

// fail ends a launch with one answer that says how far it got and where its logs are. The run folder stays: it is what a
// failed launch leaves for the person (or agent) who reads it afterwards.
func (s *session) fail(err error) int {
	result := map[string]any{"ok": false, "error": "rn", "message": err.Error(), "device_started": s.started,
		"forward_log": filepath.Join(s.run, "forward.log")}
	said := nextstep.Said{Hint: "the logs of this launch are in " + s.run}
	var hinted *nextError
	if errors.As(err, &hinted) {
		if own := hinted.in(s.env, s.opts); !own.IsZero() {
			said = own // the answer's "run" names the folder with the logs
			if hinted.kind != "" {
				result["error"] = hinted.kind
			}
		}
	}
	if s.started { // by this launch
		down := s.env.said(nil, nextstep.Frostline("down").Hint("the device of this launch is still up: end it, then run this again. "+said.Hint))
		if said.Next != "" {
			down.Or = append([]string{said.Next}, said.Or...)
		}
		said = down
	}
	sayNext(result, said)
	var held *heldError
	if errors.As(err, &held) {
		maps.Copy(result, held.fields) // its next step takes the place of the one above (settle)
	}
	s.answer(result, false)
	return 1
}

func forwardRow(port int, role, address string) map[string]any {
	return map[string]any{"role": role, "port": port, "local": fmt.Sprintf("127.0.0.1:%d", port), "device": fmt.Sprintf("%s:%d", address, port)}
}

// arming is the start of a session's forwards, beside what else comes before its `up`: each start is a process of its own that asks the
// box for its lease, and Metro's first build needs none of it.
type arming struct {
	stop context.CancelFunc
	done chan struct{}
	err  error
}

// arm starts the forwards, one at a time: each is armed (or refused) before the next. s.forward is the arming's until it is over.
func (s *session) arm(ctx context.Context, o *Options, log io.Writer) *arming {
	ctx, stop := context.WithCancel(ctx)
	a := &arming{stop: stop, done: make(chan struct{})}
	go func() {
		defer close(a.done)
		for i, port := range append([]int{o.Port}, o.Forward...) {
			role := "backend"
			var handler func(net.Conn)
			if i == 0 {
				role, handler = "metro", s.front.Handle
			}
			fwd, err := StartForward(ctx, s.env.CLI, port, log, i != 0, handler)
			if err != nil {
				a.err = err
				return
			}
			s.forward = append(s.forward, sessionForward{fwd: fwd, port: port, role: role})
			if s.forward[i].addr, a.err = awaitArmed(ctx, fwd, port, i != 0); a.err != nil {
				return
			}
		}
	}()
	return a
}

// armed waits for the forwards; all of them have to reach this machine at PUBLIC, the address the app is given.
func (s *session) armed(a *arming, public string) error {
	<-a.done
	if a.err != nil {
		return a.err
	}
	for _, f := range s.forward {
		if f.addr != public {
			return errors.New(forwardOf(f.port, f.role != "metro") + "the device forward address changed during prewarm; retry the launch")
		}
	}
	return nil
}

// disarm ends the forwards, those too that still start.
func (s *session) disarm(a *arming) {
	a.stop()
	<-a.done
	for _, f := range s.forward {
		f.fwd.Close()
	}
}

// forwardOf begins what is said of a forward that is not Metro's.
func forwardOf(port int, backend bool) string {
	if !backend {
		return ""
	}
	return fmt.Sprintf("port %d: ", port)
}

func awaitArmed(ctx context.Context, fwd *Forward, port int, backend bool) (string, error) {
	where := forwardOf(port, backend)
	var hello map[string]any
	select {
	case hello = <-fwd.Hello():
	case <-time.After(helloWait):
		return "", fmt.Errorf("%sthe device forward did not start within 25 seconds", where)
	case <-ctx.Done():
		return "", fmt.Errorf("%sinterrupted", where)
	}
	if !ok(hello) {
		message := text(hello, "message")
		if message == "" {
			message = "the device forward refused the launch"
		}
		return "", &nextError{msg: where + message, said: nextIn(hello), next: anew().Hint("read forward_log in this answer and mend what it says first")}
	}
	if armed, _ := hello["armed"].(bool); !armed {
		return "", &nextError{msg: where + errDeviceUp.msg, next: errDeviceUp.next}
	}
	return text(hello, "address"), nil
}

// launch starts the session and holds its forwards until the device goes down; answer prints the one JSON line that says how
// the launch went (once, just before the session starts to wait when it is ready).
func (e *Env) launch(ctx context.Context, o *Options, dir string, answer func(map[string]any, bool)) int { //nolint:gocyclo // one launch, in the order the box needs
	run, err := os.MkdirTemp(dir, "run-")
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	pruneRuns(dir, run)
	inner := answer
	var s *session
	answer = func(result map[string]any, ready bool) { // every launch leaves its answer beside its logs
		result["run"] = run
		opt := "--dev-client"
		if o.Project != "" {
			opt = "--go"
		}
		bonjourNext(result, opt, o.Port)
		if ok(result) && metroWatchesNothing(o.Port) {
			warn(result, "this Metro was started with CI set: it does not watch your files, so a saved edit does not show. Stop it and start it with: "+
				metroLine(opt, o.Port))
		}
		e.sayError(ctx, result, s.source())
		e.settle(result, o)
		writeResult(run, result)
		inner(result, ready)
	}
	front := NewFront(FrontConfig{
		UpstreamHost: o.Host, UpstreamPort: o.Port, PublicHost: "127.0.0.1",
		LogPath: filepath.Join(run, "front.log"), EventsPath: filepath.Join(run, "events.jsonl"), PrewarmPath: filepath.Join(run, "prewarm.json"),
	})
	s = &session{env: e, front: front, dir: dir, run: run, answer: answer, opts: o}
	front.metroEnd = s.metroEnd
	lock, err := s.lockSession(ctx)
	if err != nil {
		return s.fail(err)
	}
	defer func() { _ = lock.Close() }()
	early, enough := context.WithCancel(ctx) // both only read, and Metro takes a second or more to start
	defer enough()
	route := s.ask(early, "net", "status")
	var status *question
	if e.takesSpare() {
		status = s.ask(early, "status")
	}
	if o.Project != "" { // after the lock, which then stays until this Metro has ended: the next session starts its own
		stop, merr := s.projectMetro(ctx, o)
		if merr != nil {
			return s.fail(merr)
		}
		defer stop()
	}
	if failures := s.preflight(ctx, o); len(failures) > 0 {
		parts := make([]string, len(failures))
		for i, f := range failures {
			parts[i] = f.Role + ": " + f.Why
		}
		answer(map[string]any{
			"ok": false, "error": "preflight", "message": strings.Join(parts, ". "),
			"next":     nextstep.Words("Start these servers on this machine (Frostline never starts them), or drop the port from --forward or .frostline.yaml. The device was not touched."),
			"failures": failures,
		}, false)
		return 1
	}
	socketPath := filepath.Join(dir, "control")
	if len(socketPath) > maxSocketPath {
		return s.fail(fmt.Errorf("the RN state folder %s is too long for the session's control socket (%d characters, at most %d): set XDG_STATE_HOME to a shorter folder",
			dir, len(socketPath), maxSocketPath))
	}
	_ = os.Remove(socketPath)
	if err = s.freeDevice(ctx, o, status); err != nil {
		return s.fail(err)
	}
	forwardLog, err := os.OpenFile(filepath.Join(run, "forward.log"), os.O_WRONLY|os.O_CREATE|os.O_APPEND|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- inside the private run folder
	if err != nil {
		return s.fail(err)
	}
	defer func() { _ = forwardLog.Close() }()
	forwards := s.arm(ctx, o, forwardLog)
	defer s.disarm(forwards)
	where, err := route.wait() // the device's address goes by its name: it is the same however early it was asked for
	if err != nil {
		return s.fail(err)
	}
	address, perr := netip.ParseAddr(text(where, "address"))
	if !ok(where) || perr != nil {
		message := text(where, "message")
		if message == "" {
			message = "could not resolve the device forward address"
		}
		return s.fail(errors.New(message))
	}
	public := address.String()
	front.SetPublicHost(public)
	limit := PrewarmLimit()
	if o.PrewarmLimit > 0 && o.PrewarmLimit < limit {
		limit = o.PrewarmLimit
	}
	prewarm := front.Prewarm(ctx, limit)
	if state, _ := prewarm["state"].(string); state != "done" && state != "skipped" {
		message, _ := prewarm["error"].(string)
		if message == "" {
			message = "Metro did not finish prewarming"
		}
		answer(map[string]any{"ok": false, "error": "cold-bundle", "message": message, "prewarm": prewarm,
			"next": anew().Hint("check the packager's output first: Metro must be able to serve the bundle"), "front_log": filepath.Join(run, "front.log")}, false)
		return 1
	}
	if err = s.armed(forwards, public); err != nil {
		return s.fail(err)
	}
	return s.hold(ctx, o, &holdArgs{socketPath: socketPath, public: public, run: run, prewarm: prewarm}, answer)
}

// inUse says whether a status is of a device somebody runs. A spare that Frostline keeps booted for the device's next `up` is not;
// a launch that has no supervisor yet, a second after somebody typed it, is.
func inUse(status map[string]any) bool {
	alive, _ := status["supervisor_alive"].(bool)
	spare, _ := status["standby"].(bool)
	return alive && !spare || startsNow(status)
}

func startsNow(status map[string]any) bool { return text(status, "state") == "orphaned" }

var errDeviceUp = &nextError{msg: "the selected device is already up",
	next: nextstep.Frostline("status").Hint("what runs on it? When it is yours, end it with down and run this again; or give --device another name")}

// startsNowWait is how long such a launch has to say whether it is a spare. Its supervisor comes within a second. A variable so a
// test can lower it.
var startsNowWait = 15 * time.Second

// question is one that only reads, put to the device while something else is waited for.
type question struct {
	asked  time.Time
	done   chan struct{}
	answer map[string]any
	err    error
}

func (s *session) ask(ctx context.Context, words ...string) *question {
	q := &question{asked: time.Now(), done: make(chan struct{})}
	go func() {
		defer close(q.done)
		q.answer, q.err = s.env.CLI.JSON(ctx, words, 30*time.Second)
	}()
	return q
}

func (q *question) wait() (map[string]any, error) {
	<-q.done // CLI.JSON ends with its context and after its limit
	return q.answer, q.err
}

// statusHolds is how old the device's status may be when the launch goes by it: Metro can take a minute to start. A variable so a test can lower it.
var statusHolds = 5 * time.Second

// deviceStatus is the device's status once it is no launch without a supervisor, or the last one after startsNowWait.
func (s *session) deviceStatus(ctx context.Context) (state map[string]any, err error) {
	bounded, cancel := context.WithTimeout(ctx, startsNowWait)
	defer cancel()
	look := func(context.Context) (bool, error) {
		state, err = s.env.CLI.JSON(ctx, []string{"status"}, 30*time.Second)
		return !startsNow(state), err
	}
	_ = sampler.Until(bounded, sampler.Retry, 500*time.Millisecond, look) // it ends with the state it saw last, or with err
	return state, errors.Join(err, ctx.Err())
}

// takesSpare says whether this session's `up` can have the spare that Frostline boots after a `down`: it carries the app's arguments
// (Metro's address), and the forwards armed before it wait past a spare that it cannot use. A machine behind a context may have a
// Frostline from before that: there a spare ends first, or the `up` would throw it away and the forwards with it.
func (e *Env) takesSpare() bool { return e.Context == "" }

// freeDevice refuses a device that is up, or that phones keep out of the machine. Where the spare is no use (takesSpare) it ends it, or its
// wish for one. The stop names the session this look saw: the spare, or the ended session whose `down` wished for one.
// So it leaves alone a launch that somebody types after the look, and a spare that somebody claims; the next look finds it.
// early is the status asked for before Metro was there, or nil: a free device is free by it while it is young. Nothing is refused or ended by it.
func (s *session) freeDevice(ctx context.Context, o *Options, early *question) error {
	if early != nil {
		state, err := early.wait()
		if err == nil && !startsNow(state) && s.env.refusal(o, state) == nil && time.Since(early.asked) < statusHolds {
			return nil
		}
	}
	for look := range 4 {
		state, err := s.deviceStatus(ctx)
		if err != nil {
			return err
		}
		if held := s.env.refusal(o, state); held != nil {
			return held
		}
		if s.env.takesSpare() {
			return nil
		}
		spare, _ := state["standby"].(bool)
		id := text(state, "session")
		if last, _ := state["last"].(map[string]any); id == "" {
			id = text(last, "session") // one that has ended stands there alone
		}
		if id == "" || look > 0 && !spare {
			return nil
		}
		if _, err = s.env.CLI.JSON(ctx, []string{"down", "--only-unclaimed", "--no-refill", "--session", id}, 60*time.Second); err != nil {
			return err
		}
	}
	return &nextError{msg: "the spare that Frostline keeps booted for this device does not end", next: errDeviceUp.next}
}

type holdArgs struct {
	prewarm    map[string]any
	socketPath string
	public     string
	run        string
}

func (s *session) hold(ctx context.Context, o *Options, h *holdArgs, answer func(map[string]any, bool)) int {
	e := s.env
	defer func() { _ = os.Remove(h.socketPath) }()
	listener, err := new(net.ListenConfig).Listen(ctx, "unix", h.socketPath)
	if err != nil {
		return s.fail(err)
	}
	defer func() { _ = listener.Close() }()
	rows := make([]any, len(s.forward))
	for i, f := range s.forward {
		rows[i] = forwardRow(f.port, f.role, f.addr)
	}
	s.mu.Lock()
	s.id = ""
	s.mu.Unlock()
	hctx, stop := context.WithCancel(ctx)
	defer stop()
	go s.serveControl(hctx, listener)
	go s.front.HealthLoop(hctx)
	args, err := appArgs(fmt.Sprintf("%s:%d", h.public, o.Port), o.AppArgs)
	if err != nil {
		return s.fail(err)
	}
	upArgs := append(append([]string{"up", o.App, "--minutes", strconv.Itoa(o.Minutes)}, args...), o.UpOptions...)
	s.started = true // from here a failure leaves the device up (the box may have started it even when the answer is lost)
	if o.Queue > 0 {
		upArgs = append(upArgs, fmt.Sprintf("--queue=%d", o.Queue))
	}
	result, err := e.CLI.JSON(ctx, upArgs, 420*time.Second+time.Duration(o.Queue)*time.Second)
	if err != nil {
		return s.fail(err)
	}
	e.inLineAgain(o, result)
	missed := false            // the app is up but what was asked for never showed: the session keeps the device and its forwards
	var trouble map[string]any // the app is up, and it shows an error, or not the label, or nothing of the project; or no edit will show
	if ok(result) {
		trouble = e.trouble(ctx, o, o.Project, s.metroLog, s.appAsked(ctx, o), true)
		if trouble == nil && !e.patientUp(o) {
			trouble = e.errorTrouble(o, e.errorOnScreen(ctx, 0, s.place))
		}
	}
	if ok(result) && trouble == nil && o.WaitFor != "" {
		seen := e.awaitLabel(ctx, &labelAsk{label: o.WaitFor, given: o.LabelWait, place: s.place, moving: s.bundling})
		if trouble = e.trouble(ctx, o, o.Project, s.metroLog, s.appAsked(ctx, o), true); trouble == nil { // Metro may have ended meanwhile
			trouble = e.labelTrouble(o, seen)
		}
		if trouble == nil {
			result["app_ready"] = seen.box
		}
	}
	baked := trouble == nil && ok(result) && s.bakedJS(ctx, result) // it shows its own JavaScript, so "ready" would promise edits that never come
	s.mu.Lock()
	s.id = text(result, "session")
	s.mu.Unlock()
	var ended []string
	for _, f := range s.forward {
		select {
		case <-f.fwd.Closed():
			ended = append(ended, strconv.Itoa(f.port))
		default:
		}
	}
	if len(ended) > 0 {
		trouble = nil
		result["ok"], result["error"] = false, "forward-ended"
		result["message"] = fmt.Sprintf("the forward for port %s ended while the app started", strings.Join(ended, ", "))
	}
	if baked && len(ended) == 0 {
		result["ok"], result["error"], result["device_started"] = false, "unsupported", true
		result["message"] = o.App + " is a release build: it carries its own JavaScript and asked Metro for none, so no edit would show"
		sayNext(result, nextstep.Said{})
		result["next"] = nextstep.Frostline("rn", "down").Or(nextstep.Frostline("rn", "push", o.App)).Hint("end this session; then the other command puts this " +
			"project's JavaScript into the app, again after each edit. Or add a development build (Debug, arm64 simulator) and use rn up with that")
	}
	result["front_log"] = filepath.Join(h.run, "front.log")
	if s.metroLog != "" {
		result["metro_log"] = s.metroLog
	}
	receipt := map[string]any{}
	for _, key := range []string{"state", "seconds", "status"} {
		if value, found := h.prewarm[key]; found {
			receipt[key] = value
		}
	}
	result["prewarm"] = receipt
	if o.ConfigPath != "" {
		result["config"] = o.ConfigPath
	}
	if trouble != nil {
		missed = true
		result = shortUp(result)
		result["ok"], result["session_kept"] = false, true
		maps.Copy(result, trouble)
	}
	if ok(result) || missed {
		result["forwards"], result["keeper_pid"] = rows, os.Getpid()
		result["metro_url"] = fmt.Sprintf("http://%s:%d", h.public, o.Port) // for a deep link built from it (a dev client's launcher URL)
	}
	answer(result, ok(result))
	if !ok(result) && !missed {
		return 1
	}
	select {
	case <-s.forward[0].fwd.Closed(): // the Metro forward ends with the device; the others end with it
	case <-ctx.Done():
	}
	if missed {
		return 1
	}
	return 0
}

// upKept are the keys of the box's `up` that an answer keeps when the app came up and is not what was asked for: what it says of the phone's
// start is not what the caller has to read then.
var upKept = []string{"ok", "device", "session", "state", "warning", "ends_with_session", "front_log", "metro_log", "metro_url", "prewarm", "config", "forwards", "keeper_pid"}

func shortUp(result map[string]any) map[string]any {
	out := map[string]any{}
	for _, key := range upKept {
		if value, found := result[key]; found {
			out[key] = value
		}
	}
	return out
}

// errorTrouble is trouble's answer for an app that is up and shows a JavaScript error: nil when it shows none.
func (e *Env) errorTrouble(o *Options, broken *appError) map[string]any {
	if broken == nil {
		return nil
	}
	return broken.answer(e.Device, reloadStep(o))
}

// patientUp says whether this `rn up` waits for a label to the end whatever the screen shows, an error too (Env.patient).
func (e *Env) patientUp(o *Options) bool { return o.WaitFor != "" && e.patient(o.LabelWait) }

// labelTrouble is trouble's answer for a wait for --wait-for that ended without the label: nil when it is there.
func (e *Env) labelTrouble(o *Options, seen *labelAnswer) map[string]any {
	switch {
	case seen.found:
		return nil
	case seen.broken != nil:
		return e.errorTrouble(o, seen.broken)
	case seen.gone:
		return appEnded(seen.box, strconv.Quote(o.WaitFor))
	}
	return seen.notReady(o)
}

// reloadStep is the `rn reload` that proves what this `rn up` was to show.
func reloadStep(o *Options) nextstep.Step {
	if o.WaitFor == "" {
		return nextstep.Frostline("rn", "reload")
	}
	return nextstep.Frostline("rn", "reload", "--expect", o.WaitFor)
}

// bundling says whether a bundle is on its way to the app.
func (s *session) bundling() bool {
	s.front.logMu.Lock()
	defer s.front.logMu.Unlock()
	return s.front.app.bundleActive > 0
}

// bakedJSWait is how long an app that carries a bundle has, once it is up, to ask Metro for one.
const bakedJSWait = 5 * time.Second

// bakedJS says whether the app that just came up runs the JavaScript inside it: it carries a bundle, and it asked Metro for none,
// not even within bakedJSWait. A debug build that carries a bundle asks Metro all the same, so the bundle alone proves nothing.
func (s *session) bakedJS(ctx context.Context, up map[string]any) bool {
	app, _ := up["app"].(map[string]any)
	if carries, _ := app["embedded_js_bundle"].(bool); !carries {
		return false
	}
	bounded, cancel := context.WithTimeout(ctx, bakedJSWait)
	defer cancel()
	return !s.front.BundleAsked(bounded) && ctx.Err() == nil
}

// sameUser says whether the peer of a control connection is this account.
func sameUser(conn *net.UnixConn) bool { return peerIsCaller(conn) }

func (s *session) serveControl(ctx context.Context, listener net.Listener) {
	go func() { <-ctx.Done(); _ = listener.Close() }()
	for {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		go func() {
			defer func() { _ = conn.Close() }()
			_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
			unix, _ := conn.(*net.UnixConn)
			reply := s.control(ctx, unix, conn)
			_ = conn.SetWriteDeadline(time.Now().Add(5 * time.Second)) // an answer that waited has the whole time it waited for
			printJSON(conn, reply)
		}()
	}
}

func (s *session) control(ctx context.Context, unix *net.UnixConn, conn net.Conn) map[string]any {
	if unix == nil || !sameUser(unix) {
		return map[string]any{"ok": false, "error": "permission"}
	}
	line, _ := bufio.NewReader(io.LimitReader(conn, controlLineMax)).ReadString('\n')
	line = strings.TrimSpace(line)
	words := strings.Fields(line)
	if len(words) == 3 && words[0] == "bundle" {
		return s.awaitBundle(ctx, conn, words[1], words[2])
	}
	if frames, asked := strings.CutPrefix(line, "symbolicate "); asked {
		_ = conn.SetDeadline(time.Now().Add(symbolicateWait + 5*time.Second))
		return s.placeReply(ctx, frames)
	}
	if ask, asked := strings.CutPrefix(line, "tree "); asked {
		_ = conn.SetDeadline(time.Now().Add(treeAll + 5*time.Second))
		return s.treeReply(ctx, ask)
	}
	if ask, asked := strings.CutPrefix(line, "renders "); asked {
		_ = conn.SetDeadline(time.Now().Add(treeAll + 5*time.Second))
		return s.rendersReply(ctx, ask)
	}
	switch line {
	case "errors":
		return s.errorsReply(ctx)
	case "status":
		out := s.front.Status()
		s.mu.Lock()
		out["session"], out["keeper_pid"] = nilIfEmpty(s.id), os.Getpid()
		if s.opts != nil { // what a later rn up compares before it adopts this session (adoptable)
			out["rn_app"], out["metro_port"], out["forward_ports"] = s.opts.App, s.opts.Port, append([]int{}, s.opts.Forward...)
			if s.opts.Project != "" {
				out["project"] = s.opts.Project
			}
		}
		if from := s.source(); from.Path != "" {
			out["metro_log"], out["metro_phones"], out["metro_loaded"] = from.Path, from.Phones, from.Loaded
		}
		rows := make([]any, len(s.forward))
		for i, f := range s.forward {
			row := forwardRow(f.port, f.role, f.addr)
			live := true
			select {
			case <-f.fwd.Closed():
				live = false
			default:
			}
			row["live"] = live
			rows[i] = row
		}
		out["forwards"] = rows
		s.mu.Unlock()
		return out
	case "reload":
		return s.front.Reload()
	case "devmenu":
		return s.front.DevMenu()
	}
	return map[string]any{"ok": false, "error": "usage"}
}

// awaitBundle is the control verb "bundle SINCE LIMIT": it answers with the status when the app's bundle request that began at or
// after SINCE (Unix seconds) has ended, or with a timeout after LIMIT seconds. The wait is on the bundle record's own changes.
func (s *session) awaitBundle(ctx context.Context, conn net.Conn, sinceText, limitText string) map[string]any {
	since, err := strconv.ParseFloat(sinceText, 64)
	limit, limitErr := strconv.ParseFloat(limitText, 64)
	if err != nil || limitErr != nil || !(limit > 0 && limit <= maxBundleWaitS) {
		return map[string]any{"ok": false, "error": "usage"}
	}
	_ = conn.SetDeadline(time.Time{})
	waitCtx, cancel := context.WithTimeout(ctx, time.Duration(limit*float64(time.Second)))
	defer cancel()
	status, done := s.front.WaitBundle(waitCtx, since)
	if !done {
		return map[string]any{"ok": false, "error": "timeout"}
	}
	s.mu.Lock()
	status["session"], status["keeper_pid"] = nilIfEmpty(s.id), os.Getpid()
	s.mu.Unlock()
	return status
}

// maxBundleWaitS bounds one bundle wait on the control socket.
const maxBundleWaitS = 600

func nilIfEmpty(value string) any {
	if value == "" {
		return nil
	}
	return value
}

var errNoSession = errors.New("no RN session is running for this device: start one with frostline rn up")

// liveSession is what the running session says of itself.
func (e *Env) liveSession(ctx context.Context, dir string) (map[string]any, error) {
	return e.controlWithin(ctx, dir, "status", 10*time.Second)
}

// controlWithin asks the running session (its private control socket) for status, a reload or an event in it: the answer has up to `within`
// to come.
func (e *Env) controlWithin(ctx context.Context, dir, verb string, within time.Duration) (map[string]any, error) {
	socket := filepath.Join(dir, "control")
	if _, err := os.Lstat(socket); errors.Is(err, os.ErrNotExist) {
		return nil, errNoSession
	}
	conn, err := dialTimeout(ctx, "unix", socket, 10*time.Second)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ECONNREFUSED) {
			return nil, errNoSession
		}
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(within))
	stop := context.AfterFunc(ctx, func() { _ = conn.SetDeadline(time.Unix(1, 0)) }) // an interrupt ends the wait for the answer
	defer stop()
	if unix, isUnix := conn.(*net.UnixConn); isUnix && !sameUser(unix) {
		return nil, errors.New("the RN session belongs to another account")
	}
	if _, err = conn.Write([]byte(verb + "\n")); err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	line, err := bufio.NewReaderSize(conn, 65536).ReadBytes('\n')
	if err != nil && len(line) == 0 {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, fmt.Errorf("rn: %w", err)
	}
	var reply map[string]any
	if err = json.Unmarshal(line, &reply); err != nil {
		return nil, fmt.Errorf("rn: the session sent an unreadable answer: %w", err)
	}
	if reply == nil {
		return nil, errNoSession
	}
	return reply, nil
}
