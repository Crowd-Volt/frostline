package rn

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
)

// The Metro of a project `rn up` opens in Expo Go: the caller's own when it already runs, else one the session starts and ends.

const (
	loopbackHost   = "127.0.0.1"
	metroStartWait = 90 * time.Second
	metroStopWait  = 5 * time.Second
	metroProbe     = 200 * time.Millisecond
)

// metroSettings are what Expo's Metro needs beside a device: no Bonjour (it would hold UDP 5353, which a device needs), and
// `localhost` as 127.0.0.1 (else it can listen on [::1] only).
const metroSettings = "EXPO_UNSTABLE_BONJOUR=0 NODE_OPTIONS=--dns-result-order=ipv4first"

// metroLine is what to type for an Expo Metro of one's own; opt is "--go" for Expo Go, "--dev-client" for a development build.
func metroLine(opt string, port int) string {
	return fmt.Sprintf("env -u CI %s npx expo start %s --host localhost --port %d", metroSettings, opt, port)
}

// metroWatchesNothing says whether the Metro on this port was started with CI set. It then serves the app and no edit shows.
// Unknown (another machine's /proc, another account's process) is false.
func metroWatchesNothing(port int) bool {
	_, owners := PortListeners(port)
	for _, owner := range owners {
		data, err := hostReadFile(fmt.Sprintf("/proc/%d/environ", owner.PID))
		if err != nil {
			continue
		}
		for _, entry := range strings.Split(string(data), "\x00") {
			if value, found := strings.CutPrefix(entry, "CI="); found && value != "" && value != "0" && value != "false" {
				return true
			}
		}
	}
	return false
}

// metroEnviron is the environment of a Metro we start. CI goes: with it Metro does not watch the files, and no edit ever shows.
func metroEnviron(environ []string) []string {
	node := "--dns-result-order=ipv4first"
	out := make([]string, 0, len(environ)+2)
	for _, entry := range environ {
		name, value, _ := strings.Cut(entry, "=")
		switch {
		case name == "CI" || name == "EXPO_UNSTABLE_BONJOUR" || strings.HasPrefix(name, "FROSTLINE_"):
		case strings.HasPrefix(name, "NODE_CHANNEL_"): // a node parent's own channel, on the number our lock file gets
		case name == "NODE_OPTIONS":
			node = strings.TrimSpace(value + " " + node)
		default:
			out = append(out, entry)
		}
	}
	return append(out, "EXPO_UNSTABLE_BONJOUR=0", "NODE_OPTIONS="+node)
}

// served is what a port of this machine answers with.
type served int

const (
	nothing  served = iota // nobody listens
	silence                // a listener that says nothing in time: a busy Metro does that too
	stranger               // an answer that is not Metro's
	packager               // Metro
)

// metroAt asks what serves a port of this machine: Metro names its project in a header of /status. Nothing there is ("", false).
func metroAt(ctx context.Context, port int) (root string, answers bool) {
	root, what := servedAt(ctx, port)
	return root, what != nothing
}

func servedAt(ctx context.Context, port int) (root string, what served) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	_ = sampler.Until(ctx, sampler.ForeignServer, metroProbe, func(ctx context.Context) (bool, error) {
		root, what = askPort(ctx, port)
		return what != silence, nil // a Metro that is ending takes a connection and drops it
	})
	return root, what
}

func askPort(ctx context.Context, port int) (root string, what served) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+net.JoinHostPort(loopbackHost, strconv.Itoa(port))+"/status", http.NoBody)
	if err != nil {
		return "", nothing
	}
	client := http.Client{Transport: &http.Transport{DisableKeepAlives: true}} // no proxy: this machine's own port
	answer, err := client.Do(request)
	switch {
	case errors.Is(err, syscall.ECONNREFUSED):
		return "", nothing
	case err != nil && strings.Contains(err.Error(), "malformed HTTP"):
		return "", stranger
	case err != nil:
		return "", silence
	}
	defer func() { _ = answer.Body.Close() }()
	body, err := io.ReadAll(io.LimitReader(answer.Body, 4096))
	switch {
	case strings.Contains(string(body), "packager-status:running"):
		return projectRoot(answer.Header.Get("X-React-Native-Project-Root")), packager
	case err != nil:
		return "", silence
	}
	return "", stranger
}

// projectRoot reads the folder Metro names. Since SDK 54 Expo sends it as a URL would hold it ("/My%20App"); before, as it is, one
// byte for a letter such as é.
func projectRoot(header string) string {
	plain, err := url.PathUnescape(header)
	if err != nil {
		plain = header
	}
	letters := make([]rune, 0, len(header))
	for _, b := range []byte(header) {
		letters = append(letters, rune(b))
	}
	for _, name := range []string{plain, header, string(letters)} {
		if _, err := os.Stat(name); err == nil {
			return name
		}
	}
	return plain
}

func sameFolder(a, b string) bool {
	one, err := os.Stat(a)
	two, terr := os.Stat(b)
	return err == nil && terr == nil && os.SameFile(one, two)
}

// projectMetro makes sure this project's Metro answers on the port. stop ends this session's use of a Metro of ours, and with the
// last use that Metro; a Metro of the caller's own is left alone.
func (s *session) projectMetro(ctx context.Context, o *Options) (stop func(), err error) {
	dir := s.dir
	if dir == "" {
		if dir, err = s.env.stateDirectory(); err != nil {
			return nil, err
		}
	}
	seat, err := metroSeatAt(ctx, filepath.Dir(dir), o.Port, doorWait)
	if err != nil {
		return nil, err
	}
	defer seat.closeDoor()
	unused, project := seat.unused(), seat.mark().Project
	root, answers := metroAt(ctx, o.Port)
	if seat.alive() {
		if answers && sameFolder(root, o.Project) {
			s.metroLog = seat.log()
			return seat.share(ctx, s.env.Device)
		}
		if unused { // another project's, or one that no longer answers: no session is left that needs it
			seat.end(ctx)
			root, answers = metroAt(ctx, o.Port)
		}
	}
	switch {
	case !unused && !sameFolder(project, o.Project):
		return nil, s.portServes(ctx, o, "the Metro of another project ("+project+")")
	case answers && root != "" && sameFolder(root, o.Project):
		return func() {}, nil
	case answers && root != "":
		return nil, s.portServes(ctx, o, "the Metro of another project ("+root+")")
	case answers:
		return nil, s.portServes(ctx, o, "something that is not this project's Metro")
	}
	if conn, derr := dialTimeout(ctx, "tcp", net.JoinHostPort("::1", strconv.Itoa(o.Port)), time.Second); derr == nil {
		_ = conn.Close()
		return nil, &nextError{msg: fmt.Sprintf("something listens on [::1]:%d only, where a device cannot reach it: a Metro started without %s", o.Port, metroSettings),
			next: anew().Hint("stop it first: this command starts Metro itself. Or start your own with: " + metroLine("--go", o.Port))}
	}
	if o.RunningMetro {
		return nil, startsPrograms(o.Project, noMetro(o))
	}
	return s.startMetro(ctx, o, seat)
}

func (s *session) portServes(ctx context.Context, o *Options, what string) error {
	return &nextError{kind: "busy", msg: fmt.Sprintf("port %d of this machine already serves %s", o.Port, what), next: nextstep.Frostline(upWords(o, freePortAfter(ctx, o))...)}
}

// startsPrograms is the answer to a caller that may open a project but not run its programs: an agent's rn tool. The agent may have
// no shell, and Expo's tools run the project's own files, which such an agent can write: starting them for it would be one.
// missing is what is not ready.
func startsPrograms(project, missing string) error {
	return &nextError{kind: "unsupported", msg: missing + ", and this tool starts none of the project's programs", next: anew().Hint("in a shell in the project, " + project)}
}

func noMetro(o *Options) string {
	return fmt.Sprintf("no Metro of this project runs on port %d", o.Port)
}

// freePortAfter is the next port of this machine that nothing listens on and this call does not forward.
func freePortAfter(ctx context.Context, o *Options) int {
	for port := o.Port + 1; port < min(o.Port+50, 65536); port++ {
		if slices.Contains(o.Forward, port) {
			continue
		}
		if canListen(ctx, loopbackHost, port) && canListen(ctx, "::1", port) {
			return port
		}
	}
	return o.Port + 1
}

// canListen says whether nobody has this port of this address. An address this machine does not have is nobody's.
func canListen(ctx context.Context, host string, port int) bool {
	listener, err := new(net.ListenConfig).Listen(ctx, "tcp", net.JoinHostPort(host, strconv.Itoa(port)))
	if err == nil {
		_ = listener.Close()
	}
	return !errors.Is(err, syscall.EADDRINUSE)
}

// startMetro runs the project's own `expo start` in a process group of its own, with its output beside the port's locks, and returns
// once it answers for this project. An Expo project that cannot start says why in that output, so its end is the message.
func (s *session) startMetro(ctx context.Context, o *Options, seat *metroSeat) (func(), error) {
	project, err := findExpoProject(o.Project)
	if err != nil {
		return nil, err
	}
	if project == nil {
		return nil, fmt.Errorf("%s is no Expo project", o.Project)
	}
	log, err := hostOpen(seat.log(), os.O_WRONLY|os.O_CREATE|os.O_TRUNC|os.O_APPEND|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = log.Close() }()
	alive, err := seat.open("alive")
	if err != nil {
		return nil, err
	}
	if !tryLock(alive, syscall.LOCK_EX) {
		_ = alive.Close()
		return nil, s.portServes(ctx, o, "a Metro that does not end")
	}
	if err = seat.setMark(metroMark{Project: project.dir}); err != nil { // the last Metro's number is somebody else's by now
		_ = alive.Close()
		return nil, err
	}
	cmd := exec.Command("node", filepath.Join(project.expo, "bin", "cli"), "start", "--go", "--host", "localhost", "--port", strconv.Itoa(o.Port)) //nolint:gosec,noctx // the project's own Expo; the seat ends its whole group
	cmd.Dir, cmd.Env, cmd.Stdout, cmd.Stderr = project.dir, metroEnviron(os.Environ()), log, log
	cmd.ExtraFiles = []*os.File{alive} // from here Metro holds this lock, for as long as it lives
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	err = cmd.Start()
	_ = alive.Close()
	if err != nil {
		if errors.Is(err, exec.ErrNotFound) {
			return nil, errNoNode
		}
		return nil, fmt.Errorf("rn: Metro did not start: %w", err)
	}
	ended := make(chan struct{})
	go func() { _ = cmd.Wait(); close(ended) }()
	if err = seat.setMark(metroMark{Project: project.dir, Group: cmd.Process.Pid}); err != nil {
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		return nil, err
	}
	s.metroLog = seat.log()
	wait, cancel := context.WithTimeout(ctx, metroStartWait)
	defer cancel()
	other := "" // what answers on our port and is not this project
	err = sampler.Wake(wait, sampler.ForeignServer, metroProbe, func() <-chan struct{} { return ended }, func(ctx context.Context) (bool, error) {
		root, answers := metroAt(ctx, o.Port)
		switch {
		case answers && sameFolder(root, project.dir):
			return true, nil
		case answers && root != "":
			other = root
			return false, errPortTaken
		}
		select {
		case <-ended:
			return false, errMetroEnded
		default:
			return false, nil
		}
	})
	if err == nil {
		return seat.share(ctx, s.env.Device)
	}
	seat.end(ctx)
	if other != "" {
		return nil, s.portServes(ctx, o, "the Metro of another project ("+other+")")
	}
	why := fmt.Sprintf("Metro did not answer within %d s", int(metroStartWait.Seconds()))
	switch {
	case errors.Is(err, errMetroEnded):
		why = errMetroEnded.Error()
	case ctx.Err() != nil:
		why = "interrupted while Metro started"
	}
	return nil, &nextError{msg: why + ": " + firstTrouble(s.metroLog), next: anew().Hint("read " + s.metroLog + " and mend what it says first")}
}

var (
	errMetroEnded = errors.New("the project's Metro ended while it started")
	errPortTaken  = errors.New("another Metro took the port")
)

// metroGone says what is wrong with the Metro of a running session: "" when it serves what the session shows.
func metroGone(ctx context.Context, port int, project string) string {
	root, what := servedAt(ctx, port)
	switch {
	case what == nothing:
		return fmt.Sprintf("the app is up, but its Metro on port %d has ended: no edit shows", port)
	case project != "" && what == stranger: // an app of the caller's own may have a packager that is not Metro
		return fmt.Sprintf("the app is up, but its Metro has ended and something else answers on port %d: no edit shows", port)
	case project != "" && root != "" && !sameFolder(root, project):
		return fmt.Sprintf("the app is up, but port %d now serves another project (%s)", port, root)
	}
	return ""
}

// appAskWait is how long Expo Go has, once it is up, to ask Metro for the project's JavaScript. A variable so a test can lower it.
var appAskWait = time.Minute

// appAsked is what the app asked Metro for, once Expo Go has come for the project's JavaScript, has got an error instead, or had its
// time.
func (s *session) appAsked(ctx context.Context, o *Options) map[string]any {
	if o.Project != "" && metroGone(ctx, o.Port, o.Project) == "" {
		bounded, cancel := context.WithTimeout(ctx, appAskWait)
		defer cancel()
		s.front.BundleAsked(bounded)
	}
	app, _ := s.front.Status()["app"].(map[string]any)
	return app
}

// notShown says why Expo Go shows nothing of the project, from what it asked Metro for; "" when it came for its JavaScript.
func notShown(app map[string]any) string {
	if bundle, _ := app["bundle"].(map[string]any); bundle != nil {
		return ""
	}
	if manifest, _ := app["manifest"].(map[string]any); text(manifest, "state") == "failed" {
		return "Expo Go asked Metro for this project and got an error, so nothing of the project shows. " + cut(strings.Join(strings.Fields(text(manifest, "error")), " "), 400)
	}
	return "Expo Go has not asked Metro for this project's JavaScript, so nothing of the project shows"
}

// trouble says why nothing of the project shows, or no edit will, though the app is up: nil when nothing is wrong. The session is
// kept, so what is there can be looked at. app is what the app asked Metro for; metroLog is "" for a Metro of the caller's own. An app
// of the caller's own may have a first screen that is not React Native's, so only Expo Go must have asked. ours says that this call started the
// session: one that ran before it may be somebody's work, and is looked at first.
func (e *Env) trouble(ctx context.Context, o *Options, project, metroLog string, app map[string]any, ours bool) map[string]any {
	gone := ""
	if o.Host == loopbackHost {
		gone = metroGone(ctx, o.Port, project)
	}
	over, then := nextstep.Frostline("rn", "down"), "then run this again"
	if !ours {
		over, then = nextstep.Frostline("rn", "status"), "when that session is yours, end it with rn down and run this again"
	}
	switch {
	case gone != "" && metroLog != "":
		return e.withNext(map[string]any{"error": "no-metro", "message": gone}, o, over.Hint(then+"; why Metro ended is in "+metroLog))
	case gone != "":
		return e.withNext(map[string]any{"error": "no-metro", "message": gone}, o,
			nextstep.Frostline("rn", "reload").Hint("start your packager again on port "+strconv.Itoa(o.Port)+" first; the app mostly connects to it by itself"))
	}
	if why := notShown(app); project != "" && why != "" {
		hint := "look says what the phone shows instead; to start over, end the session with rn down, if it is yours, and run this again"
		if metroLog != "" {
			hint += "; Metro's output is in " + metroLog
		}
		return e.withNext(map[string]any{"error": "not-ready", "message": why}, o, nextstep.Frostline("look").Or(over).Hint(hint))
	}
	return nil
}

// troubleRx is a line of Metro's output that says why it ended.
var troubleRx = lazyre.New(`(?i)error\b|outdated|unsupported|cannot |unable to|not found|being used`)

// firstTrouble is the first such line (later ones are often its consequence), or the output's end when there is none.
func firstTrouble(log string) string {
	data, _ := hostReadFile(log)
	text := ansiRE.ReplaceAllString(string(data), "")
	for line := range strings.Lines(text) {
		if troubleRx.MatchString(line) && !strings.HasPrefix(line, "Starting ") { // "Starting project at", with a folder's name
			return cut(strings.TrimSpace(line), 400)
		}
	}
	return strings.Join(strings.Fields(strings.ToValidUTF8(text[max(0, len(text)-400):], "")), " ")
}

// openExpo is the front's part of `rn up` for an Expo project: everything the device needs before the session starts.
func (e *Env) openExpo(ctx context.Context, o *Options, dir string) (*expoGo, error) {
	p, checked := o.expo, o.App == ""
	if p == nil {
		return nil, nil //nolint:nilnil // an app of the caller's own
	}
	o.App, o.Project, o.picked = expoGoPrefix+p.sdk, p.dir, checked
	if e.running(ctx, dir) != nil {
		return nil, nil //nolint:nilnil // a session runs: rn up answers for it (adopt)
	}
	root, _ := metroAt(ctx, o.Port)
	served := sameFolder(root, p.dir)
	if o.RunningMetro { // the check and the download are the shell's too: this caller opens what is ready
		if !served {
			return nil, startsPrograms(p.dir, noMetro(o))
		}
		there, err := e.hasApp(ctx, o.App)
		if err == nil && !there {
			err = startsPrograms(p.dir, o.App+" is not an added app here")
		}
		return nil, err
	}
	if err := e.opens(ctx, o, p, checked, served); err != nil {
		return nil, err
	}
	got, err := e.ensureExpoGo(ctx, p, dir)
	if err == nil {
		e.say("rn up: starting the phone and opening %s in Expo Go", p.dir)
	}
	return got, err
}

// opens refuses a project that this machine's Node or Expo Go cannot run. Both are looked at beside one another, and a Node that is too old
// is told first: what else is wrong may come from it.
func (e *Env) opens(ctx context.Context, o *Options, p *expoProject, checked, served bool) error {
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	node := make(chan error, 1)
	go func() {
		var err error
		if !served { // else a node of the caller's own runs it
			err = p.nodeFits(ctx)
		}
		if err != nil {
			stop()
		}
		node <- err
	}()
	var warning string
	var err error
	if checked {
		warning, err = e.fits(ctx, p)
	}
	if nerr := <-node; nerr != nil {
		return nerr
	}
	if checked && err == nil {
		o.warning = warning
	}
	return err
}
