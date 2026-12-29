package main

// The Metal source compiler (flmslc.py serve, or msl-hold in its place: the same PID). worker.py starts it before it execs the launch
// worker, so it is this process's child and the leader of its own session. An app only drops a request into a folder and waits 20 s for
// the answer: it cannot tell a compiler that is gone from one that is busy. So the launch worker, which lives as long as the phone,
// starts it again.

import (
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// shaderAgain is the least time between two starts: a compiler that cannot run on this machine is not started over and over. An app
// waits longer than that for a shader, so one that was asked for meanwhile still comes.
const shaderAgain = 10 * time.Second

type shaderService struct {
	argv  []string
	pid   int // 0: it has ended
	since float64
}

// shaderServiceOf is the service that ARGS name, nil for none.
func shaderServiceOf(args []string) *shaderService {
	pid, err := strconv.Atoi(argStr(args, "--shader-service"))
	if err != nil || pid <= 1 {
		return nil
	}
	s := &shaderService{pid: pid}
	_ = json.Unmarshal([]byte(argStr(args, "--shader-argv")), &s.argv)
	if s.since, err = strconv.ParseFloat(argStr(args, "--shader-since"), 64); err != nil {
		s.since = monoNow()
	}
	return s
}

// ended says whether the service has ended, and takes what it left: what it had started goes with it (a compile that is running).
func (s *shaderService) ended() bool {
	if s.pid == 0 {
		return true
	}
	fd, err := pidfdOpen(s.pid)
	if err == nil {
		up := len(pollIn([]int{fd}, 0)) == 0
		_ = syscall.Close(fd)
		if up {
			return false
		}
	}
	var ws syscall.WaitStatus
	_ = syscall.Kill(-s.pid, syscall.SIGKILL) // before it is reaped: until then its PID is nobody else's
	if p, err := syscall.Wait4(s.pid, &ws, syscall.WNOHANG, nil); p != s.pid && err == nil {
		return false
	}
	s.pid = 0
	return true
}

// again starts the service once more as worker.py did (flmsl_service.start).
func (s *shaderService) again(run string) {
	s.since = monoNow()
	out, err := os.OpenFile(filepath.Join(run, "flmsl.log"), os.O_WRONLY|os.O_CREATE|os.O_APPEND|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0o666)
	if err != nil {
		logf("flmsl.log: %v", err)
		return
	}
	defer func() { _ = out.Close() }()
	null, err := os.Open(os.DevNull)
	if err != nil {
		return
	}
	defer func() { _ = null.Close() }()
	var env []string
	for _, e := range os.Environ() {
		if !strings.HasPrefix(e, "FLMSL_") { // those are for the developer's command, never for the service
			env = append(env, e)
		}
	}
	pid, _, err := syscall.StartProcess(s.argv[0], s.argv, &syscall.ProcAttr{Env: env, Files: []uintptr{null.Fd(), out.Fd(), out.Fd()}, Sys: &syscall.SysProcAttr{Setsid: true}})
	if err != nil {
		logf("the shader compiler cannot be started again: %v", err)
		return
	}
	s.pid = pid
	logf("the shader compiler had ended; started again as %d", pid)
}

// keepUntil returns when the runner PID has ended or UNTIL has come, and starts the service again whenever it ends before that.
func (s *shaderService) keepUntil(run string, runner int, until float64, args []string) {
	for monoNow() < until && !waitEnd(runner, 0) {
		left := time.Duration(max(0, until-monoNow()) * float64(time.Second))
		items := []restItem{{'p', runner}, {'t', int(min(max(1, math.Ceil(left.Seconds())), math.MaxInt32))}}
		if s != nil && len(s.argv) > 0 {
			if s.ended() {
				if due := time.Duration((s.since-monoNow())*float64(time.Second)) + shaderAgain; due > 0 {
					waitEnd(runner, min(left, due))
					continue
				}
				if s.again(run); s.pid == 0 {
					continue
				}
			}
			items = append(items, restItem{'p', s.pid})
			args = withArg(withArg(args, "--shader-service", strconv.Itoa(s.pid)), "--shader-since", strconv.FormatFloat(s.since, 'f', 3, 64))
		}
		restAgain(restText(nil, items...), append([]string{"launch-worker"}, args...), nil)
		if s == nil || len(s.argv) == 0 { // the runner alone: the caller waits for it
			return
		}
		waitEnd(runner, left, s.pid)
	}
}

// waitEnd waits for the end of PID or of one of OTHERS, at most LIMIT, and says whether PID has ended. It reaps nothing.
func waitEnd(pid int, limit time.Duration, others ...int) bool {
	fds := make([]int, 0, 1+len(others))
	defer func() {
		for _, fd := range fds {
			_ = syscall.Close(fd)
		}
	}()
	for _, p := range append([]int{pid}, others...) {
		fd, err := pidfdOpen(p)
		if err != nil {
			return true // the caller looks for itself
		}
		fds = append(fds, fd)
	}
	pollIn(fds, int(min(max(1, limit/time.Millisecond), math.MaxInt32)))
	return len(pollIn(fds[:1], 0)) > 0
}

// withArg is ARGS with NAME's value VALUE.
func withArg(args []string, name, value string) []string {
	out := append([]string{}, args...)
	for i := 0; i+1 < len(out); i++ {
		if out[i] == name {
			out[i+1] = value
			return out
		}
	}
	return append(out, name, value)
}

// stop ends the service as flmsl_service.stop does: SIGTERM to the group, 5 s, SIGKILL.
func (s *shaderService) stop() {
	if s == nil || s.ended() {
		return
	}
	_ = syscall.Kill(-s.pid, syscall.SIGTERM)
	if _, ended := waitPidfd(s.pid, 5*time.Second); !ended {
		_ = syscall.Kill(-s.pid, syscall.SIGKILL)
		_, _ = waitPidfd(s.pid, 5*time.Second)
	}
}
