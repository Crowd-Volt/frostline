package rn

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/internal/sampler"
)

// The Metro of a project `rn up` opens in Expo Go: the caller's own when it already runs, else one the session starts and ends.

const (
	metroStartWait = 90 * time.Second
	metroStopWait  = 5 * time.Second
	metroProbe     = 200 * time.Millisecond
	metroLogTail   = 1200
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
		case name == "NODE_OPTIONS":
			node = strings.TrimSpace(value + " " + node)
		default:
			out = append(out, entry)
		}
	}
	return append(out, "EXPO_UNSTABLE_BONJOUR=0", "NODE_OPTIONS="+node)
}

// metroAt asks what serves a port of this machine: Metro names its project in a header of /status. Nothing there is ("", false).
func metroAt(ctx context.Context, port int) (root string, answers bool) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+net.JoinHostPort("127.0.0.1", strconv.Itoa(port))+"/status", http.NoBody)
	if err != nil {
		return "", false
	}
	client := http.Client{Transport: &http.Transport{DisableKeepAlives: true}} // no proxy: this machine's own port
	answer, err := client.Do(request)
	if err != nil {
		return "", !errors.Is(err, syscall.ECONNREFUSED)
	}
	defer func() { _ = answer.Body.Close() }()
	body, _ := io.ReadAll(io.LimitReader(answer.Body, 4096))
	if !strings.Contains(string(body), "packager-status:running") {
		return "", true
	}
	return answer.Header.Get("X-React-Native-Project-Root"), true
}

// projectMetro makes sure this project's Metro answers on the port. stop ends the one it started and leaves the caller's own.
func (s *session) projectMetro(ctx context.Context, o *Options) (stop func(), err error) {
	nothing := func() {}
	root, answers := metroAt(ctx, o.Port)
	switch {
	case answers && root != "" && sameFolder(root, o.Project):
		return nothing, nil
	case answers:
		what := "something that is not Metro"
		if root != "" {
			what = "the Metro of another project (" + root + ")"
		}
		return nil, &nextError{kind: "busy", msg: fmt.Sprintf("port %d of this machine already serves %s", o.Port, what),
			next: fmt.Sprintf("frostline rn up --port %d", o.Port+1)}
	}
	if conn, derr := dialTimeout(ctx, "tcp", net.JoinHostPort("::1", strconv.Itoa(o.Port)), time.Second); derr == nil {
		_ = conn.Close()
		return nil, &nextError{msg: fmt.Sprintf("something listens on [::1]:%d only, where a device cannot reach it: a Metro started without %s", o.Port, metroSettings),
			next: "stop it and run frostline rn up again (it starts Metro itself), or start your own with: " + metroLine("--go", o.Port)}
	}
	return s.startMetro(ctx, o)
}

func sameFolder(a, b string) bool {
	one, err := os.Stat(a)
	two, terr := os.Stat(b)
	return err == nil && terr == nil && os.SameFile(one, two)
}

// startMetro runs the project's own `expo start` in a process group of its own, with its output in the run folder, and returns
// once it answers. An Expo project that cannot start says why in that output, so its end is the message.
func (s *session) startMetro(ctx context.Context, o *Options) (func(), error) {
	project, err := findExpoProject(o.Project)
	if err != nil {
		return nil, err
	}
	if project == nil {
		return nil, fmt.Errorf("%s is no Expo project", o.Project)
	}
	s.metroLog = filepath.Join(s.run, "metro.log")
	log, err := hostOpen(s.metroLog, os.O_WRONLY|os.O_CREATE|os.O_APPEND|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = log.Close() }()
	cmd := exec.Command("node", filepath.Join(project.expo, "bin", "cli"), "start", "--go", "--host", "localhost", "--port", strconv.Itoa(o.Port)) //nolint:gosec,noctx // the project's own Expo; stop ends its whole group
	cmd.Dir, cmd.Env, cmd.Stdout, cmd.Stderr = project.dir, metroEnviron(os.Environ()), log, log
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err = cmd.Start(); err != nil {
		if errors.Is(err, exec.ErrNotFound) {
			return nil, errNoNode
		}
		return nil, fmt.Errorf("rn: Metro did not start: %w", err)
	}
	ended := make(chan struct{})
	go func() { _ = cmd.Wait(); close(ended) }()
	stop := func() { endGroup(cmd.Process.Pid, ended) }
	wait, cancel := context.WithTimeout(ctx, metroStartWait)
	defer cancel()
	err = sampler.Wake(wait, sampler.ForeignServer, metroProbe, func() <-chan struct{} { return ended }, func(ctx context.Context) (bool, error) {
		if root, answers := metroAt(ctx, o.Port); answers && root != "" {
			return true, nil
		}
		select {
		case <-ended:
			return false, errMetroEnded
		default:
			return false, nil
		}
	})
	if err == nil {
		return stop, nil
	}
	stop()
	why := fmt.Sprintf("Metro did not answer within %d s", int(metroStartWait.Seconds()))
	switch {
	case errors.Is(err, errMetroEnded):
		why = errMetroEnded.Error()
	case ctx.Err() != nil:
		why = "interrupted while Metro started"
	}
	return nil, &nextError{msg: why + ": " + tail(s.metroLog, metroLogTail), next: "its whole output: " + s.metroLog}
}

var errMetroEnded = errors.New("the project's Metro ended while it started")

// endGroup ends a program and what it started: asked first, killed after metroStopWait.
func endGroup(pid int, ended <-chan struct{}) {
	_ = syscall.Kill(-pid, syscall.SIGTERM)
	select {
	case <-ended:
	case <-time.After(metroStopWait):
	}
	_ = syscall.Kill(-pid, syscall.SIGKILL) // a helper that outlived it; nothing left is no error
	<-ended
}

// tail is the end of a log, on one line.
func tail(path string, most int) string {
	data, _ := hostReadFile(path)
	if len(data) > most {
		data = data[len(data)-most:]
	}
	return strings.Join(strings.Fields(string(data)), " ")
}

// openExpo is the front's part of `rn up` for an Expo project: everything the device needs before the session starts.
func (e *Env) openExpo(ctx context.Context, o *Options, dir string) (*expoGo, error) {
	p, checked := o.expo, o.App == ""
	if p == nil {
		return nil, nil //nolint:nilnil // an app of the caller's own
	}
	o.App, o.Project = expoGoPrefix+p.sdk, p.dir
	if live, err := e.control(ctx, dir, "status"); err == nil && ok(live) {
		return nil, nil //nolint:nilnil // it runs: rn up answers for that session
	}
	if checked {
		if err := e.fits(ctx, p); err != nil {
			return nil, err
		}
	}
	got, err := e.ensureExpoGo(ctx, p, dir)
	if err == nil {
		e.say("rn up: starting the phone and opening %s in Expo Go", p.dir)
	}
	return got, err
}
