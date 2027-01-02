package rn

import (
	"bufio"
	"cmp"
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/cli/lforward"
	"frostline/internal/sampler"
)

// The test binary doubles as the Frostline front: the CLI a session calls is this binary with RN_FAKE_FRONT set, answering
// the box's verbs from fixed text and playing the box end of `_forward-agent`.
func TestMain(m *testing.M) {
	if os.Getenv("RN_FAKE_FRONT") == "1" {
		os.Exit(fakeFront(os.Args[1:]))
	}
	os.Exit(m.Run())
}

func fakeFront(args []string) int {
	dir := os.Getenv("RN_FAKE_DIR")
	for len(args) > 1 && args[0] == "--device" {
		args = args[2:]
	}
	if len(args) == 0 {
		return 2
	}
	say := func(text string) int { _, _ = os.Stdout.WriteString(text + "\n"); return 0 }
	_ = appendFile(filepath.Join(dir, "asked.log"), args[0]+"\n")
	switch args[0] {
	case "status":
		if _, err := os.Stat(filepath.Join(dir, "spare")); err == nil {
			return say(`{"ok":true,"supervisor_alive":true,"standby":true,"session":"spare-1"}`)
		}
		if _, err := os.Stat(filepath.Join(dir, "in-use")); err == nil {
			return say(`{"ok":true,"supervisor_alive":true}`)
		}
		if answer, found := nextAnswer(filepath.Join(dir, "status")); found {
			return say(answer)
		}
		if _, err := os.Stat(filepath.Join(dir, "app-up")); err == nil {
			return say(`{"ok":true,"supervisor_alive":true,"state":"ready","session":"s-1"}`)
		}
		return say(`{"ok":true,"supervisor_alive":false}`)
	case "net":
		return say(`{"ok":true,"address":"127.150.2.3","forwards":[]}`)
	case "_forward-agent":
		return fakeAgent(dir, args[1:])
	case "up":
		_ = appendFile(filepath.Join(dir, "up.log"), strings.Join(args, " ")+"\n")
		_ = os.Remove(filepath.Join(dir, "spare"))                        // taken, or ended by this up
		if _, err := os.Stat(filepath.Join(dir, "up-5353")); err == nil { // the box's words, MEASURED 2026-12-18
			return say(`{"ok":false,"error":"launch-failed","message":"run.sh exited before the launch prefix: run-sh.log: ` +
				`UDP/5353 still held by this user: | UNCONN 0 0 0.0.0.0:5353 0.0.0.0:* users:((\"node\",pid=142413,fd=59))",` +
				`"next":"frostline report --run agent-1 --out ."}`)
		}
		if _, err := os.Stat(filepath.Join(dir, "up-baked")); err == nil { // an app with main.jsbundle inside
			_ = os.WriteFile(filepath.Join(dir, "app-up"), nil, 0o600) //nolint:gosec // the test's own file
			return say(`{"ok":true,"session":"s-1","app":{"embedded_js_bundle":true}}`)
		}
		if script := os.Getenv("RN_FAKE_WHILE_UP"); script != "" { // what happens while the phone starts
			_ = exec.Command("sh", "-c", script).Run() //nolint:gosec,noctx // the test's own words
		}
		if answer, found := nextAnswer(filepath.Join(dir, "up-says")); found {
			return say(answer)
		}
		_ = os.WriteFile(filepath.Join(dir, "app-up"), nil, 0o600) //nolint:gosec // the test's own file
		return say(`{"ok":true,"session":"s-1"}`)
	case "look":
		if answer, found := nextAnswer(filepath.Join(dir, "looks")); found { // before what stays there
			return say(answer)
		}
		if data, err := os.ReadFile(filepath.Join(dir, "look")); err == nil { //nolint:gosec // the test's own file
			return say(string(data))
		}
		return say(`{"ok":true,"labels":[{"label":"10:27\u202fPM"},{"label":"Fern"},{"label":"Continue"}]}`)
	case "logs":
		if data, err := os.ReadFile(filepath.Join(dir, "logs")); err == nil { //nolint:gosec // the test's own file
			return say(string(data))
		}
		return say(`{"ok":true,"lines":[]}`)
	case "tap":
		_ = appendFile(filepath.Join(dir, "tap.log"), strings.Join(args[1:], " ")+"\n")
		_ = os.Rename(filepath.Join(dir, "look-tapped"), filepath.Join(dir, "look")) // what the tap brings
		_ = os.Remove(filepath.Join(dir, "wait-miss"))
		return say(`{"ok":true}`)
	case "wait":
		if len(args) > 1 && args[1] == "--still" {
			_ = appendFile(filepath.Join(dir, "still.log"), strings.Join(args[2:], " ")+"\n")
			if _, err := os.Stat(filepath.Join(dir, "moving")); err == nil {
				return say(`{"ok":false,"error":"timeout"}`)
			}
			if data, err := os.ReadFile(filepath.Join(dir, "still-says")); err == nil { //nolint:gosec // the test's own file
				return say(string(data))
			}
			return say(`{"ok":true}`)
		}
		_ = appendFile(filepath.Join(dir, "wait.log"), strings.Join(args[1:], " ")+"\n")
		if script := os.Getenv("RN_FAKE_WHILE_WAITING"); script != "" {
			_ = exec.Command("sh", "-c", script).Run() //nolint:gosec,noctx // the test's own words
		}
		if data, err := os.ReadFile(filepath.Join(dir, "wait-takes")); err == nil { //nolint:gosec // the test's own file
			takes, _ := time.ParseDuration(string(data))
			time.Sleep(takes)
		}
		if os.Remove(filepath.Join(dir, "wait-once")) == nil { // the label is there for this one look only
			return say(`{"ok":true}`)
		}
		if data, err := os.ReadFile(filepath.Join(dir, "wait-miss")); err == nil { //nolint:gosec // the test's own file
			return say(cmp.Or(string(data), `{"ok":false,"error":"timeout","near_matches":["Welcome to Expo"]}`))
		}
		return say(`{"ok":true}`)
	case "fake-node":
		return fakeNode(dir, args[1:])
	case "app": // rn push adds its app
		if len(args) > 1 && args[1] == "list" {
			data, _ := os.ReadFile(filepath.Join(dir, "apps.json"))                              //nolint:gosec // the test's own file
			_ = os.Rename(filepath.Join(dir, "apps-late.json"), filepath.Join(dir, "apps.json")) // another rn up adds one after this look
			return say(`{"ok":true,"apps":[` + string(data) + `]}`)
		}
		_ = appendFile(filepath.Join(dir, "app.log"), strings.Join(args, " ")+"\n")
		_, _ = os.Stderr.WriteString("frostline app add: first launch of this build\n")
		if os.Getenv("RN_FAKE_APP_REFUSE") != "" {
			return say(`{"ok":false,"error":"refused","message":"the app is running: stop it first"}`)
		}
		return say(`{"ok":true,"name":"pushed","js_loop":"rn up"}`)
	case "down":
		_ = appendFile(filepath.Join(dir, "down.log"), strings.Join(args, " ")+"\n")
		_ = os.Remove(filepath.Join(dir, "spare"))
		_ = os.Remove(filepath.Join(dir, "app-up"))
		entries, _ := filepath.Glob(filepath.Join(dir, "agent-*.pid"))
		for _, name := range entries {
			data, _ := os.ReadFile(name) //nolint:gosec // the test's own file
			if pid, err := strconv.Atoi(string(data)); err == nil {
				_ = syscall.Kill(pid, syscall.SIGTERM)
			}
		}
		return say(`{"ok":true}`)
	case "rn":
		if os.Getenv("RN_FAKE_ASK_WAIT") != "" {
			appAskWait, _ = time.ParseDuration(os.Getenv("RN_FAKE_ASK_WAIT"))
			startsNowWait = appAskWait
		}
		if holds, err := time.ParseDuration(os.Getenv("RN_FAKE_STATUS_HOLDS")); err == nil {
			statusHolds = holds
		}
		env := &Env{JSON: true, IO: IO{Stdin: os.Stdin, Stdout: os.Stdout, Stderr: os.Stderr}, Home: os.Getenv("HOME"), Device: os.Getenv("RN_FAKE_DEVICE"),
			Context: os.Getenv("RN_FAKE_CONTEXT"),
			CLI:     CLI{Argv: []string{os.Args[0]}, Env: os.Environ()}}
		code, err := Run(context.Background(), env, args[1:])
		if err != nil {
			_, _ = os.Stderr.WriteString(err.Error() + "\n")
			return 2
		}
		return code
	}
	return 2
}

func appendFile(path, text string) error {
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600) //nolint:gosec // the test's own file
	if err != nil {
		return err //nolint:wrapcheck // test helper
	}
	defer func() { _ = file.Close() }()
	_, err = file.WriteString(text)
	return err //nolint:wrapcheck // test helper
}

// fakeAgent is the box end of `_forward-agent`: HELLO, then (RN_FAKE_PROBE) one device connection through the forward whose
// reply is written to agent-PORT.got, then it waits for its input to close or a TERM.
func fakeAgent(dir string, args []string) int {
	port := ""
	for i := 0; i+1 < len(args); i++ {
		if args[i] == "--port" {
			port = args[i+1]
		}
	}
	_ = os.WriteFile(filepath.Join(dir, "agent-"+port+".pid"), []byte(strconv.Itoa(os.Getpid())), 0o600) //nolint:gosec // the test's own file
	switch os.Getenv("RN_FAKE_REFUSE") {                                                                 // the box's helper refuses before the agent's first frame
	case "stderr":
		_, _ = os.Stderr.WriteString("{\"ok\": false, \"error\": \"permission\", \"message\": \"start forwards on a device assigned to your member account\", \"next\": \"frostline forward ls; ask the box admin\"}\n")
		return 1
	case "stdout":
		_, _ = os.Stdout.WriteString("{\"ok\": false, \"error\": \"unsupported\", \"message\": \"forward is switched off on a shared box\"}\n")
		return 1
	case "silent":
		return 3
	}
	mux := lforward.NewMux(os.Stdin, os.Stdout)
	if mux.Send(lforward.FrameHello, 0, []byte(`{"ok":true,"armed":true,"address":"127.150.2.3"}`)) != nil {
		return 1
	}
	request := "ping"
	if os.Getenv("RN_FAKE_METRO") == port || os.Getenv("RN_FAKE_METRO") == "any" {
		path := "/status"
		if asks := os.Getenv("RN_FAKE_ASKS"); asks != "" {
			path = asks
		}
		request = "GET " + path + " HTTP/1.0\r\n\r\n"
	}
	if os.Getenv("RN_FAKE_PROBE") == "1" {
		_ = mux.Send(lforward.FrameOpen, 1, []byte(`{"id":"rn-`+port+`"}`))
	}
	var got []byte
	for {
		frame, err := mux.Recv()
		if err != nil {
			return 0
		}
		switch frame.Type {
		case lforward.FrameOpened:
			_ = mux.Send(lforward.FrameData, frame.Conn, []byte(request))
			if request == "ping" {
				continue
			}
		case lforward.FrameData:
			got = append(got, frame.Payload...)
			_ = os.WriteFile(filepath.Join(dir, "agent-"+port+".got"), got, 0o600) //nolint:gosec // the test's own file
		}
	}
}

func portOf(t *testing.T, addr net.Addr) int {
	t.Helper()
	tcp, isTCP := addr.(*net.TCPAddr)
	if !isTCP {
		t.Fatalf("not a TCP address: %v", addr)
	}
	return tcp.Port
}

// nextAnswer is what the fake box says next: one answer a line of the test's file, the last one stays.
func nextAnswer(file string) (string, bool) {
	data, err := os.ReadFile(file) //nolint:gosec // the test's own file
	if err != nil {
		return "", false
	}
	first, rest, more := strings.Cut(string(data), "\n")
	if more && rest != "" { // in one step: a wait asks the phone several things at once, and another call found the file empty while it was written
		next := file + strconv.Itoa(os.Getpid())
		if os.WriteFile(next, []byte(rest), 0o600) == nil { //nolint:gosec // the test's own file
			_ = os.Rename(next, file)
		}
	}
	return first, true
}

type fakeBox struct {
	env      *Env
	metro    *httptest.Server
	builds   *atomic.Pointer[func(*http.Request)] // called before Metro answers with a build
	backend  net.Listener
	dir      string
	metroTCP int
	backTCP  int
}

func newFakeBox(t *testing.T, probe bool) *fakeBox {
	t.Helper()
	state, err := os.MkdirTemp("", "r") // short: the control socket's path must fit a unix socket address
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(state) })
	dir := t.TempDir() // before the next line: cleanups run last first, and a session that still ends writes in here
	t.Cleanup(func() { endWhatItStarted(t, state) })
	t.Setenv("XDG_STATE_HOME", state)
	t.Setenv("HOME", state)
	t.Setenv("GORACE", "atexit_sleep_ms=0") // under the race detector every call of the fake front would end a second later
	builds := &atomic.Pointer[func(*http.Request)]{}
	metro := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/status" {
			if project, rerr := os.ReadFile(filepath.Join(dir, "metro-root")); rerr == nil { //nolint:gosec // the test's own file
				w.Header().Set("X-React-Native-Project-Root", string(project))
			}
			_, _ = io.WriteString(w, "packager-status:running")
			return
		}
		if r.URL.Path == "/symbolicate" {
			fakeSymbolicate(w, r, dir)
			return
		}
		if first := builds.Load(); first != nil {
			(*first)(r)
		}
		_, _ = io.WriteString(w, "{}")
	}))
	t.Cleanup(metro.Close)
	backend, lerr := new(net.ListenConfig).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if lerr != nil {
		t.Fatal(lerr)
	}
	t.Cleanup(func() { _ = backend.Close() })
	go func() {
		for {
			conn, aerr := backend.Accept()
			if aerr != nil {
				return
			}
			go func() { defer func() { _ = conn.Close() }(); _, _ = io.Copy(conn, conn) }()
		}
	}()
	metroPort, backPort := portOf(t, metro.Listener.Addr()), portOf(t, backend.Addr())
	environ := append(os.Environ(), "RN_FAKE_FRONT=1", "RN_FAKE_DIR="+dir, "RN_FAKE_METRO="+strconv.Itoa(metroPort), "FROSTLINE_CONTEXT=lab", "RN_FAKE_DEVICE=d1")
	if probe {
		environ = append(environ, "RN_FAKE_PROBE=1")
	}
	return &fakeBox{dir: dir, metro: metro, backend: backend, metroTCP: metroPort, backTCP: backPort, builds: builds,
		// the shell of an agent, whose waits end early; patient_test.go has the other one
		env: &Env{JSON: true, AgentShell: true, Home: state, Device: "d1", Cwd: t.TempDir(), IO: IO{Stdin: strings.NewReader(""), Stdout: io.Discard, Stderr: io.Discard},
			CLI: CLI{Argv: []string{os.Args[0], "--device", "d1"}, Env: environ}}}
}

// endWhatItStarted ends what a test left running, known by the state folder in its environment. A failed test may leave its session, as it
// did not reach its rn down; one that passed may not.
func endWhatItStarted(t *testing.T, state string) {
	t.Helper()
	left := func() (all []string) {
		environs, _ := filepath.Glob("/proc/[0-9]*/environ")
		for _, environ := range environs {
			if strings.Contains(readAll(environ), "XDG_STATE_HOME="+state+"\x00") {
				all = append(all, filepath.Dir(environ))
			}
		}
		return all
	}
	for end := time.Now().Add(5 * time.Second); !t.Failed() && len(left()) > 0 && time.Now().Before(end); {
		time.Sleep(50 * time.Millisecond) // a program that was told to end takes a moment
	}
	for _, process := range left() {
		if !t.Failed() {
			t.Errorf("still running at the test's end: %s", strings.ReplaceAll(readAll(filepath.Join(process, "cmdline")), "\x00", " "))
		}
		_ = syscall.Kill(pidOf(filepath.Join(process, "environ")), syscall.SIGKILL)
	}
}

func (b *fakeBox) run(t *testing.T, args ...string) (map[string]any, int) {
	t.Helper()
	var out strings.Builder
	env := *b.env
	env.IO.Stdout = &out
	code, err := Run(t.Context(), &env, args)
	if err != nil {
		t.Fatal(err)
	}
	var answer map[string]any
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if err = json.Unmarshal([]byte(lines[len(lines)-1]), &answer); err != nil {
		t.Fatalf("output %q: %v", out.String(), err)
	}
	return answer, code
}

func waitFile(t *testing.T, path, want string) {
	t.Helper()
	deadline := time.After(20 * time.Second)
	for {
		data, _ := os.ReadFile(path) //nolint:gosec // the test's own file
		if strings.Contains(string(data), want) {
			return
		}
		select {
		case <-deadline:
			t.Fatalf("%s never held %q: %q", path, want, data)
		case <-time.After(50 * time.Millisecond):
		}
	}
}

func TestAttachedUp(t *testing.T) {
	box := newFakeBox(t, true)
	old := lockWait
	lockWait = 200 * time.Millisecond
	t.Cleanup(func() { lockWait = old })
	pipeR, pipeW := io.Pipe()
	env := *box.env
	env.IO.Stdout = pipeW
	done := make(chan int, 1)
	go func() {
		code, err := Run(t.Context(), &env, []string{"up", "MyApp", "--attach", "--port", strconv.Itoa(box.metroTCP), "--forward", strconv.Itoa(box.backTCP), "--wait-for", "Home"})
		if err != nil {
			t.Error(err)
		}
		_ = pipeW.Close()
		done <- code
	}()
	line, err := bufio.NewReader(pipeR).ReadBytes('\n')
	if err != nil {
		t.Fatal(err)
	}
	var result map[string]any
	if err = json.Unmarshal(line, &result); err != nil || !ok(result) {
		t.Fatalf("launch answer %q: %v", line, err)
	}
	rows, _ := result["forwards"].([]any)
	if len(rows) != 2 || !strings.Contains(string(line), `"device":"127.150.2.3:`+strconv.Itoa(box.backTCP)+`"`) {
		t.Fatalf("forwards %s", line)
	}
	if app, _ := result["app_ready"].(map[string]any); !ok(app) {
		t.Fatalf("no ready label proof: %s", line)
	}
	if result["metro_url"] != "http://127.150.2.3:"+strconv.Itoa(box.metroTCP) || result["run"] == nil {
		t.Fatalf("no dev server URL or run folder: %s", line)
	}
	waitFile(t, filepath.Join(box.dir, "up.log"), "--app-arg=127.150.2.3:"+strconv.Itoa(box.metroTCP))
	waitFile(t, filepath.Join(box.dir, "agent-"+strconv.Itoa(box.metroTCP)+".got"), "packager-status:running")
	waitFile(t, filepath.Join(box.dir, "agent-"+strconv.Itoa(box.backTCP)+".got"), "ping")
	status, code := box.run(t, "status")
	if code != 0 || !ok(status) || status["session"] != "s-1" {
		t.Fatalf("status %v", status)
	}
	forwards, _ := status["forwards"].([]any)
	for _, raw := range forwards {
		row, _ := raw.(map[string]any)
		if live, _ := row["live"].(bool); !live {
			t.Fatalf("a forward is not live: %v", status)
		}
	}
	if again, _ := box.run(t, "up", "MyApp", "--attach", "--port", strconv.Itoa(box.metroTCP)); ok(again) {
		t.Fatalf("a second session started: %v", again)
	}
	down, code := box.run(t, "down")
	if code != 0 || down["rn_session"] != "ended" {
		t.Fatalf("down %v", down)
	}
	if code = <-done; code != 0 {
		t.Fatalf("the attached session left with %d", code)
	}
	if _, err = os.Lstat(filepath.Join(mustState(t, box), "control")); err == nil {
		t.Fatal("the control socket outlived the session")
	}
	if reply, _ := box.run(t, "status"); ok(reply) {
		t.Fatalf("status of no session answered ok: %v", reply)
	}
}

func mustState(t *testing.T, box *fakeBox) string {
	t.Helper()
	dir, err := box.env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	return dir
}

// behindContext makes the phone's machine one that a context names, which may have an older Frostline.
func (b *fakeBox) behindContext() {
	b.env.Context = "lab"
	b.env.CLI.Env = append(b.env.CLI.Env, "RN_FAKE_CONTEXT=lab")
}

// After a `down` Frostline boots a spare for the device's next `up`. rn up leaves it to its own up, which takes it for the app or ends it
// (the forwards armed before wait past it), and rn down asks for the next one, as every down does.
func TestRnUpLeavesADevicesSpareToItsUp(t *testing.T) {
	for name, status := range map[string]string{
		"it waits":        `{"ok":true,"supervisor_alive":true,"standby":true,"session":"spare-1"}`,
		"it still starts": `{"ok":true,"supervisor_alive":true,"standby":true,"state":"booting","session":"spare-1"}`,
		"it is asked for": `{"ok":true,"supervisor_alive":false,"state":"ended","session":"s-old"}`,
	} {
		box := newFakeBox(t, false)
		writeFile(t, filepath.Join(box.dir, "status"), status)
		result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
		if code != 0 || !ok(result) {
			t.Fatalf("%s: answer %v (%d)", name, result, code)
		}
		_ = os.Remove(filepath.Join(box.dir, "status"))
		box.run(t, "down")
		if log := readAll(filepath.Join(box.dir, "down.log")); log != "down --json\n" {
			t.Errorf("%s: down: %q", name, log)
		}
	}
}

// The forwards are armed while Metro builds for the first time: here it does not answer before they are.
func TestTheForwardsAreArmedWhileMetroBuilds(t *testing.T) {
	box := newFakeBox(t, false)
	builds := atomic.Int32{}
	waits := func(r *http.Request) {
		if builds.Add(1) != 1 {
			return
		}
		armed := func(context.Context) (bool, error) {
			_, err := os.Stat(filepath.Join(box.dir, "agent-"+strconv.Itoa(box.backTCP)+".pid"))
			return err == nil, nil
		}
		ctx, stop := context.WithTimeout(r.Context(), 10*time.Second)
		defer stop()
		if sampler.Until(ctx, sampler.Retry, 20*time.Millisecond, armed) != nil {
			t.Error("Metro built for ten seconds and no forward was armed")
		}
	}
	box.builds.Store(&waits)
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--forward", strconv.Itoa(box.backTCP), "--prewarm-limit", "20")
	if rows, _ := result["forwards"].([]any); code != 0 || !ok(result) || len(rows) != 2 || builds.Load() == 0 {
		t.Fatalf("answer %v (%d) after %d requests to Metro", result, code, builds.Load())
	}
	box.run(t, "down")
}

// A machine behind a context may have a Frostline whose up throws a spare away and the forwards with it. There rn up ends the spare before it
// arms a forward, and rn down asks for none.
func TestRnUpEndsTheSpareOfAnotherMachine(t *testing.T) {
	box := newFakeBox(t, false)
	box.behindContext()
	writeFile(t, filepath.Join(box.dir, "spare"), "")
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
	if code != 0 || !ok(result) {
		t.Fatalf("answer %v (%d)", result, code)
	}
	box.run(t, "down")
	if log := readAll(filepath.Join(box.dir, "down.log")); log != "down --only-unclaimed --no-refill --session spare-1 --json\ndown --no-refill --json\n" {
		t.Errorf("down: %q", log)
	}
	writeFile(t, filepath.Join(box.dir, "in-use"), "")
	if result, code = box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP)); code != 1 || !strings.Contains(text(result, "message"), "is already up") {
		t.Errorf("a device in use: %v (%d)", result, code)
	}
}

// The stop names the session that the look saw. So a launch somebody types after it is left alone (domain/lifecycle.DownMismatch),
// and one that has no supervisor yet is somebody's until it says that it is a spare.
func TestRnUpEndsNothingItDidNotSee(t *testing.T) {
	const (
		over   = `{"ok":true,"supervisor_alive":false,"state":"ended","session":"s-old"}`
		none   = `{"ok":true,"state":"none","session":null}`
		starts = `{"ok":true,"supervisor_alive":false,"state":"orphaned","session":"s-new"}`
		theirs = `{"ok":true,"supervisor_alive":true,"state":"booting","session":"s-new"}`
		spare  = `{"ok":true,"supervisor_alive":true,"standby":true,"state":"booting","session":"s-new"}`
		stop   = "down --only-unclaimed --no-refill --session "
	)
	for _, c := range []struct {
		name, want string
		status     []string
		stops      []string
	}{
		{"nothing ran here", "", []string{none}, nil},
		{"a session that ended, and may have wished for a spare", "", []string{over}, []string{"s-old"}},
		{"the spare it wished for came first", "", []string{over, spare, over}, []string{"s-old", "s-new"}},
		{"somebody's launch, a second old", "is already up", []string{starts, starts, theirs}, nil},
		{"a launch that never gets a supervisor", "is already up", []string{starts}, nil},
		{"the same after the first look", "is already up", []string{over, starts, theirs}, []string{"s-old"}},
		{"a launch that turns out to be a spare", "", []string{starts, spare, over}, []string{"s-new"}},
		{"a spare that does not end", "does not end", []string{spare}, []string{"s-new", "s-new", "s-new", "s-new"}},
	} {
		box := newFakeBox(t, false)
		box.behindContext()
		writeFile(t, filepath.Join(box.dir, "status"), strings.Join(c.status, "\n"))
		box.env.CLI.Env = append(box.env.CLI.Env, "RN_FAKE_ASK_WAIT=2s")
		result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
		if (code == 0) != (c.want == "") || !strings.Contains(text(result, "message"), c.want) {
			t.Errorf("%s: %v (%d)", c.name, result, code)
		}
		want := ""
		for _, id := range c.stops {
			want += stop + id + " --json\n"
		}
		if log := readAll(filepath.Join(box.dir, "down.log")); log != want {
			t.Errorf("%s: %q", c.name, log)
		}
		box.run(t, "down")
	}
}

func TestDetachedUp(t *testing.T) {
	box := newFakeBox(t, false)
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--wait-for", "Home")
	if code != 0 || !ok(result) || result["keeper_pid"] == nil {
		t.Fatalf("up %v (%d)", result, code)
	}
	keeper, _ := result["keeper_pid"].(float64)
	pid := int(keeper)
	if syscall.Kill(pid, 0) != nil {
		t.Fatal("the keeper is gone after the command returned")
	}
	if status, _ := box.run(t, "status"); !ok(status) {
		t.Fatalf("status %v", status)
	}
	down, code := box.run(t, "down")
	if code != 0 || down["rn_session"] != "ended" {
		t.Fatalf("down %v", down)
	}
	if syscall.Kill(pid, 0) == nil {
		// the lock is free once the keeper has exited; the process is reaped by init a moment later
		if status, _ := box.run(t, "status"); ok(status) {
			t.Fatalf("the session survived down: %v", status)
		}
	}
}

func TestDeadPort(t *testing.T) {
	box := newFakeBox(t, false)
	closed, err := new(net.ListenConfig).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	dead := portOf(t, closed.Addr())
	_ = closed.Close()
	result, code := box.run(t, "up", "MyApp", "--attach", "--port", strconv.Itoa(box.metroTCP), "--forward", strconv.Itoa(dead))
	if code != 1 || result["error"] != "preflight" || !strings.Contains(text(result, "message"), strconv.Itoa(dead)) {
		t.Fatalf("answer %v (%d)", result, code)
	}
	if _, err = os.Stat(filepath.Join(box.dir, "up.log")); err == nil {
		t.Fatal("the device was launched")
	}
	if names, _ := filepath.Glob(filepath.Join(box.dir, "agent-*")); len(names) > 0 {
		t.Fatalf("a forward was started: %v", names)
	}
}

func TestNoPackager(t *testing.T) {
	box := newFakeBox(t, false)
	box.metro.Close()
	result, code := box.run(t, "up", "MyApp", "--attach", "--port", strconv.Itoa(box.metroTCP))
	if code != 1 || result["error"] != "preflight" || !strings.Contains(text(result, "message"), "start your packager") {
		t.Fatalf("answer %v (%d)", result, code)
	}
}

func refusedBox(t *testing.T, how string) (map[string]any, int, *fakeBox) {
	t.Helper()
	box := newFakeBox(t, false)
	box.env.CLI.Env = append(box.env.CLI.Env, "RN_FAKE_REFUSE="+how)
	result, code := box.run(t, "up", "MyApp", "--attach", "--port", strconv.Itoa(box.metroTCP))
	return result, code, box
}

func TestRefusedForwardNamesTheBoxsReasonAndLeavesARun(t *testing.T) {
	result, code, box := refusedBox(t, "stderr")
	message := text(result, "message")
	if code != 1 || ok(result) || !strings.Contains(message, "closed before startup") ||
		!strings.Contains(message, "permission: start forwards on a device assigned to your member account") {
		t.Fatalf("answer %v (%d)", result, code)
	}
	if !strings.Contains(text(result, "next"), "frostline forward ls; ask the box admin") || result["device_started"] != false {
		t.Fatalf("next or device state: %v", result)
	}
	run := text(result, "run")
	if run == "" || text(result, "forward_log") != filepath.Join(run, "forward.log") {
		t.Fatalf("no run named: %v", result)
	}
	log, _ := os.ReadFile(filepath.Join(run, "forward.log")) //nolint:gosec // the test's own file
	if !strings.Contains(string(log), "device assigned to your member account") {
		t.Fatalf("forward.log %q", log)
	}
	if _, err := os.Stat(filepath.Join(run, "result.json")); err != nil {
		t.Fatalf("the run holds no answer: %v", err)
	}
	if names, _ := filepath.Glob(filepath.Join(box.dir, "up.log")); len(names) > 0 {
		t.Fatal("the device was launched after the forward refused")
	}
	status, _ := box.run(t, "status") // no session, so the answer names the run the last launch left
	last, _ := status["last_run"].(map[string]any)
	if ok(status) || last["run"] != run || !strings.Contains(text(last, "message"), "member account") {
		t.Fatalf("status %v", status)
	}
}

func TestForwardThatPrintsOnTheFrameChannelIsHeard(t *testing.T) {
	result, _, _ := refusedBox(t, "stdout")
	if !strings.Contains(text(result, "message"), "unsupported: forward is switched off on a shared box") {
		t.Fatalf("answer %v", result)
	}
}

func TestSilentForwardNamesItsExit(t *testing.T) {
	result, _, _ := refusedBox(t, "silent")
	if message := text(result, "message"); !strings.Contains(message, "closed before startup") || !strings.Contains(message, "ended with exit status 3") {
		t.Fatalf("answer %v", result)
	}
}

func TestOldRunsGoWhenANewLaunchStarts(t *testing.T) {
	dir := t.TempDir()
	runs := make([]string, 0, keepRuns+3)
	for i := range keepRuns + 3 {
		run, err := os.MkdirTemp(dir, "run-")
		if err != nil {
			t.Fatal(err)
		}
		when := time.Now().Add(time.Duration(i-100) * time.Minute)
		if err = os.Chtimes(run, when, when); err != nil {
			t.Fatal(err)
		}
		runs = append(runs, run)
	}
	keep := filepath.Join(dir, "lock")
	if err := os.WriteFile(keep, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	pruneRuns(dir, runs[0]) // the oldest is the one starting: it stays
	left := runFolders(dir)
	if len(left) != keepRuns+1 {
		t.Fatalf("%d runs left, want %d", len(left), keepRuns+1)
	}
	if _, err := os.Stat(runs[0]); err != nil {
		t.Fatalf("the current run was removed: %v", err)
	}
	if _, err := os.Stat(runs[1]); err == nil {
		t.Fatal("an old run stayed")
	}
	if _, err := os.Stat(keep); err != nil {
		t.Fatalf("a file that is not a run was removed: %v", err)
	}
}

func TestLongStatePathIsNamedBeforeAnythingStarts(t *testing.T) {
	box := newFakeBox(t, false)
	long := filepath.Join(os.Getenv("XDG_STATE_HOME"), strings.Repeat("deep", 20))
	if err := os.MkdirAll(long, 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("XDG_STATE_HOME", long)
	result, code := box.run(t, "up", "MyApp", "--attach", "--port", strconv.Itoa(box.metroTCP))
	if code != 1 || !strings.Contains(text(result, "message"), "XDG_STATE_HOME") || result["device_started"] != false {
		t.Fatalf("answer %v (%d)", result, code)
	}
	if names, _ := filepath.Glob(filepath.Join(box.dir, "agent-*")); len(names) > 0 {
		t.Fatalf("a forward was started: %v", names)
	}
}

func TestRunRecordKeepsTheShortAnswerOfALongOne(t *testing.T) {
	dir := t.TempDir()
	run := filepath.Join(dir, "run-x")
	if err := os.Mkdir(run, 0o700); err != nil {
		t.Fatal(err)
	}
	long := map[string]any{"ok": true, "session": "s-1", "metro_url": "http://127.1.2.3:8081", "app": strings.Repeat("x", 20000), "run": run}
	writeResult(run, long)
	last := lastRun(dir)
	if last == nil || last["run"] != run || last["ok"] != true {
		t.Fatalf("last run %v", last)
	}
	data, err := readPrivateText(filepath.Join(run, "result.json"))
	if err != nil || strings.Contains(data, "xxxx") {
		t.Fatalf("result.json %q: %v", data, err)
	}
}

// `frostline down` answers before the keeper of the device's session has seen its forwards close. An rn up in that moment starts the
// app again: it does not answer ok for the session that is ending (MEASURED 2026-12-25, 0.03 s after a down).
func TestUpRightAfterDownStartsTheAppAgain(t *testing.T) {
	for name, after := range map[string]string{
		"nothing on the device":                          `{"ok":true,"supervisor_alive":false,"state":"ended","session":"s-1"}`,
		"its next spare":                                 `{"ok":true,"supervisor_alive":true,"standby":true,"session":"spare-2"}` + "\n" + `{"ok":true,"supervisor_alive":false}`,
		"its next spare starts":                          `{"ok":true,"state":"orphaned","session":"spare-2"}` + "\n" + `{"ok":true,"supervisor_alive":false}`,
		"its next spare still starts at the second look": strings.Repeat(`{"ok":true,"state":"orphaned","session":"spare-2"}`+"\n", 2) + `{"ok":true,"supervisor_alive":false}`,
	} {
		t.Run(name, func(t *testing.T) {
			box := newFakeBox(t, false)
			port := strconv.Itoa(box.metroTCP)
			first, code := box.run(t, "up", "MyApp", "--port", port)
			if code != 0 || !ok(first) {
				t.Fatalf("the first up: %v (%d)", first, code)
			}
			// the device's down has answered, its forwards are still to close
			if err := os.WriteFile(filepath.Join(box.dir, "status"), []byte(after), 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Remove(filepath.Join(box.dir, "app-up")); err != nil {
				t.Fatal(err)
			}
			pid, _ := strconv.Atoi(readAll(filepath.Join(box.dir, "agent-"+port+".pid")))
			closes := time.AfterFunc(300*time.Millisecond, func() { _ = syscall.Kill(pid, syscall.SIGTERM) })
			defer closes.Stop()
			again, code := box.run(t, "up", "MyApp", "--port", port)
			if code != 0 || !ok(again) || again["already"] == true || again["keeper_pid"] == first["keeper_pid"] {
				t.Fatalf("rn up after a down answered for the ended session: %v (%d)", again, code)
			}
			if launches := readAll(filepath.Join(box.dir, "up.log")); strings.Count(launches, "up ") != 2 {
				t.Fatalf("the app was not started again: %q", launches)
			}
			_ = os.Remove(filepath.Join(box.dir, "status"))
			if down, code := box.run(t, "down"); code != 0 {
				t.Fatalf("down %v", down)
			}
		})
	}
}

// A session whose app still starts is the running one, though its device is not up yet: a second rn up starts nothing beside it.
func TestUpFindsTheSessionThatStillStarts(t *testing.T) {
	box := newFakeBox(t, false)
	old := lockWait
	lockWait = 200 * time.Millisecond
	t.Cleanup(func() { lockWait = old })
	box.env.CLI.Env = append(box.env.CLI.Env, `RN_FAKE_WHILE_UP=while [ ! -e "$RN_FAKE_DIR/go" ]; do sleep 0.05; done`)
	port := strconv.Itoa(box.metroTCP)
	done := make(chan int, 1)
	go func() {
		env := *box.env
		env.IO.Stdout = io.Discard
		code, _ := Run(t.Context(), &env, []string{"up", "MyApp", "--port", port})
		done <- code
	}()
	waitFile(t, filepath.Join(box.dir, "up.log"), "up ")
	second, code := box.run(t, "up", "MyApp", "--port", port)
	if err := os.WriteFile(filepath.Join(box.dir, "go"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if first := <-done; first != 0 {
		t.Fatalf("the first up: %d", first)
	}
	if code != 0 || second["already"] != true || strings.Count(readAll(filepath.Join(box.dir, "up.log")), "up ") != 1 {
		t.Fatalf("a second rn up while the first starts: %v (%d)", second, code)
	}
	if down, code := box.run(t, "down"); code != 0 {
		t.Fatalf("down %v", down)
	}
}

// A device that does not say its state leaves the session's own word standing, as before.
func TestUpBelievesTheSessionWhenTheDeviceSaysNothing(t *testing.T) {
	box := newFakeBox(t, false)
	port := strconv.Itoa(box.metroTCP)
	first, code := box.run(t, "up", "MyApp", "--port", port)
	if code != 0 || !ok(first) {
		t.Fatalf("the first up: %v (%d)", first, code)
	}
	if err := os.WriteFile(filepath.Join(box.dir, "status"), []byte(`{"ok":false,"error":"timeout"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	again, code := box.run(t, "up", "MyApp", "--port", port)
	if code != 0 || again["already"] != true || again["keeper_pid"] != first["keeper_pid"] {
		t.Fatalf("the running session was not taken: %v (%d)", again, code)
	}
	if down, code := box.run(t, "down"); code != 0 {
		t.Fatalf("down %v", down)
	}
}

// A --wait-for label that never shows leaves the app up, as `up` leaves a device whose launch check failed: the session keeps the
// device and its forwards, and the next rn up of the same app and ports adopts it (already) instead of being refused for a
// device the failed run left up without its forwards (EAS simulator build, 12-18). Another port is refused with the way out.
func TestMissedWaitForKeepsTheSessionForTheNextUp(t *testing.T) {
	box := newFakeBox(t, false)
	miss := filepath.Join(box.dir, "wait-miss")
	if err := os.WriteFile(miss, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	port := strconv.Itoa(box.metroTCP)
	result, code := box.run(t, "up", "MyApp", "--port", port, "--wait-for", "Welcome")
	if code == 0 || ok(result) || result["session_kept"] != true || result["error"] != "not-ready" || result["keeper_pid"] == nil {
		t.Fatalf("missed label: %v (%d)", result, code)
	}
	if said := nextIn(result); said.Next != "frostline --device d1 wait --timeout 60 Welcome" ||
		!slices.Equal(said.Or, []string{"frostline --device d1 rn up MyApp --port " + port + " --wait-for 'Welcome to Expo'"}) {
		t.Fatalf("next: %+v", said)
	}
	if said := text(result, "message"); !strings.Contains(said, `no "Welcome" on it`) || !strings.Contains(said, "Fern, Continue.") {
		t.Fatalf("message: %q", said)
	}
	keeper, _ := result["keeper_pid"].(float64)
	t.Cleanup(func() { _ = syscall.Kill(int(keeper), syscall.SIGTERM) }) // a failed check leaves no detached keeper
	if syscall.Kill(int(keeper), 0) != nil {
		t.Fatal("the keeper ended with the missed label")
	}
	if status, _ := box.run(t, "status"); !ok(status) || status["rn_app"] != "MyApp" {
		t.Fatalf("status %v", status)
	}
	if err := os.Remove(miss); err != nil {
		t.Fatal(err)
	}
	again, code := box.run(t, "up", "MyApp", "--port", port, "--wait-for", "Welcome to Expo")
	if code != 0 || !ok(again) || again["already"] != true || again["keeper_pid"] != result["keeper_pid"] {
		t.Fatalf("the next up did not adopt the session: %v (%d)", again, code)
	}
	if app, _ := again["app_ready"].(map[string]any); !ok(app) {
		t.Fatalf("no ready label proof: %v", again)
	}
	if launches, _ := os.ReadFile(filepath.Join(box.dir, "up.log")); strings.Count(string(launches), "up ") != 1 { //nolint:gosec // the test's own file
		t.Fatalf("the app was launched again: %q", launches)
	}
	other, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.backTCP))
	if code == 0 || other["error"] != "busy" || text(other, "next") != "frostline --device d1 rn status" || !strings.Contains(text(other, "hint"), "rn down") {
		t.Fatalf("another port: %v (%d)", other, code)
	}
	if down, code := box.run(t, "down"); code != 0 || down["rn_session"] != "ended" {
		t.Fatalf("down %v", down)
	}
}

// A release build shows the JavaScript inside it: "ready" would promise edits that never come (tried as a newcomer, 2026-12-22:
// the edit never showed, and the reload failed with an empty error). A debug build may carry a bundle too; it asks Metro.
func TestAReleaseBuildIsNotReadyForEdits(t *testing.T) {
	for _, tc := range []struct {
		name, asks string
		ready      bool
	}{
		{"asks Metro for nothing", "", false},
		{"carries a bundle and asks Metro", "/index.bundle?platform=ios&dev=true", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			box := newFakeBox(t, true)
			if tc.asks != "" {
				box.env.CLI.Env = append(box.env.CLI.Env, "RN_FAKE_ASKS="+tc.asks)
			}
			if err := os.WriteFile(filepath.Join(box.dir, "up-baked"), nil, 0o600); err != nil {
				t.Fatal(err)
			}
			result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP), "--wait-for", "Home")
			defer box.run(t, "down") // not a Cleanup: the test's context, which ends the keeper, is over by then
			if tc.ready {
				if code != 0 || !ok(result) || result["keeper_pid"] == nil {
					t.Fatalf("a build that asks Metro was refused: %v (%d)", result, code)
				}
				return
			}
			if code == 0 || ok(result) || result["error"] != "unsupported" || result["keeper_pid"] != nil {
				t.Fatalf("a release build was called ready: %v (%d)", result, code)
			}
			if said := nextIn(result); said.Next != "frostline --device d1 rn down" || !slices.Equal(said.Or, []string{"frostline --device d1 rn push MyApp"}) {
				t.Fatalf("next: %+v", said)
			}
		})
	}
}

// Expo's Metro holds UDP 5353 for Bonjour by default, and a device of the same user cannot start beside it: the answer says
// how to start Metro without it, not only where the box's report is.
func TestALaunchRefusedForUDP5353NamesExposBonjour(t *testing.T) {
	box := newFakeBox(t, false)
	if err := os.WriteFile(filepath.Join(box.dir, "up-5353"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	result, code := box.run(t, "up", "MyApp", "--port", strconv.Itoa(box.metroTCP))
	if code == 0 || ok(result) || !strings.Contains(text(result, "message"), held5353) {
		t.Fatalf("a launch the box refused: %v (%d)", result, code)
	}
	if said := nextIn(result); !strings.Contains(said.Hint, "EXPO_UNSTABLE_BONJOUR=0") || !strings.HasPrefix(said.Next, "frostline --device d1 rn up MyApp") {
		t.Fatalf("next: %+v", said)
	}
	if down, code := box.run(t, "down"); code != 0 {
		t.Fatalf("down %v", down)
	}
}
