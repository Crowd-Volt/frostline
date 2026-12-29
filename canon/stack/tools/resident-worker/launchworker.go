package main

// launch-worker: the installed launch worker (canon/stack/runner/launch.py INSTALLED_WORKER), same files, same order, same
// exit rules, without a resident Python. When the plan has the Metal source compiler, worker.py starts it and then execs this
// worker, which keeps it as a child and ends it after the runner.

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"
)

type launchPlan struct {
	Kind       string            `json:"kind"`
	Argv       []string          `json:"argv"`
	Env        map[string]string `json:"env"`
	Timeout    float64           `json:"timeout"`
	OutputRoot string            `json:"output_root"`
}

// selfDigestOK: the unit names the pin; a substituted binary refuses to act as the worker.
func selfDigestOK(pin string) bool {
	f, err := os.Open("/proc/self/exe")
	if err != nil {
		return false
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return false
	}
	return hex.EncodeToString(h.Sum(nil)) == pin
}

func lookPath(name, path string) string {
	if strings.Contains(name, "/") {
		return name
	}
	for _, dir := range filepath.SplitList(path) {
		if dir == "" {
			dir = "."
		}
		p := filepath.Join(dir, name)
		if st, err := os.Stat(p); err == nil && st.Mode().IsRegular() && st.Mode()&0o111 != 0 {
			return p
		}
	}
	return ""
}

// pyJSON writes a flat object the way Python's json.dumps does (", " / ": " or indent=2), keeping key order.
func pyJSON(keys []string, vals []any, indent bool) []byte {
	var b bytes.Buffer
	enc := func(v any) {
		var x bytes.Buffer
		e := json.NewEncoder(&x)
		e.SetEscapeHTML(false)
		_ = e.Encode(v)
		b.Write(asciiJSON(bytes.TrimRight(x.Bytes(), "\n")))
	}
	b.WriteString("{")
	for i, k := range keys {
		if indent {
			b.WriteString("\n  ")
		} else if i > 0 {
			b.WriteString(" ")
		}
		enc(k)
		b.WriteString(": ")
		enc(vals[i]) //nolint:nilaway // every caller passes one value per key; nilaway reads append(vals, nil) as a nil slice
		if i < len(keys)-1 {
			b.WriteString(",")
		}
	}
	if indent {
		b.WriteString("\n")
	}
	b.WriteString("}")
	return b.Bytes()
}

// asciiJSON escapes every non-ASCII rune the way Python's json.dumps (ensure_ascii) does: \uXXXX in lower-case hex, a
// surrogate pair above U+FFFF (#1184 review: the Go encoder wrote raw UTF-8). Input is valid UTF-8 JSON.
func asciiJSON(in []byte) []byte {
	var b bytes.Buffer
	for _, r := range string(in) {
		switch {
		case r < 0x80:
			b.WriteByte(byte(r))
		case r <= 0xffff:
			fmt.Fprintf(&b, "\\u%04x", r)
		default:
			r -= 0x10000
			fmt.Fprintf(&b, "\\u%04x\\u%04x", 0xd800+(r>>10), 0xdc00+(r&0x3ff))
		}
	}
	return b.Bytes()
}

// pySplitlines is Python's str.splitlines(): \n, \r\n, \r, \v, \f, \x1c-\x1e, \x85, U+2028, U+2029 end a line.
func pySplitlines(s string) []string {
	var out []string
	start := 0
	rs := []rune(s)
	for i := 0; i < len(rs); i++ {
		switch rs[i] {
		case '\n', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
			out = append(out, string(rs[start:i]))
			start = i + 1
		case '\r':
			out = append(out, string(rs[start:i]))
			if i+1 < len(rs) && rs[i+1] == '\n' {
				i++
			}
			start = i + 1
		}
	}
	if start < len(rs) {
		out = append(out, string(rs[start:]))
	}
	return out
}

func waitPidfd(pid int, timeout time.Duration) (int, bool) {
	var ws syscall.WaitStatus
	if p, err := syscall.Wait4(pid, &ws, syscall.WNOHANG, nil); err == nil && p == pid {
		return exitCode(ws), true
	}
	pfd, err := pidfdOpen(pid)
	if err == nil {
		defer func() { _ = syscall.Close(pfd) }()
		end := time.Now().Add(timeout)
		for {
			rem := time.Until(end)
			if rem <= 0 {
				break
			}
			ms := int(rem / time.Millisecond)
			if ms < 1 {
				ms = 1
			}
			if len(pollIn([]int{pfd}, ms)) > 0 {
				break
			}
		}
	} else {
		end := time.Now().Add(timeout)
		for time.Now().Before(end) {
			if p, err := syscall.Wait4(pid, &ws, syscall.WNOHANG, nil); err == nil && p == pid {
				return exitCode(ws), true
			}
			time.Sleep(50 * time.Millisecond)
		}
	}
	if p, err := syscall.Wait4(pid, &ws, syscall.WNOHANG, nil); err == nil && p == pid {
		return exitCode(ws), true
	}
	return 0, false
}

func launchWorkerMain(args []string) int {
	pin := argStr(args, "--sha256")
	if pin == "" || !selfDigestOK(pin) {
		logf("refused: this binary's digest is not the launch's pin")
		return 2
	}
	if pid, err := strconv.Atoi(argStr(args, "--shader-service")); err == nil && pid > 1 {
		defer stopShaderService(pid)
	}
	run, err := os.Getwd()
	if err != nil {
		logf("cwd: %v", err)
		return 1
	}
	if pid, err := strconv.Atoi(argStr(args, "--runner")); err == nil && pid > 1 { // from its rest
		until, _ := strconv.ParseFloat(argStr(args, "--until"), 64)
		return runnerEnds(run, pid, until, argStr(args, "--kind"), argStr(args, "--output-root"))
	}
	raw, err := os.ReadFile(filepath.Join(run, "launch.json"))
	if err != nil {
		logf("launch.json: %v", err)
		return 1
	}
	var plan launchPlan
	if err := json.Unmarshal(raw, &plan); err != nil {
		logf("launch.json: %v", err)
		return 1
	}
	if len(plan.Argv) == 0 {
		logf("launch.json: empty argv")
		return 1
	}
	create := os.O_WRONLY | os.O_CREATE | os.O_EXCL | syscall.O_CLOEXEC
	out, err := os.OpenFile(filepath.Join(run, "app.stdout"), create, 0o666)
	if err != nil {
		logf("app.stdout: %v", err)
		return 1
	}
	errf, err := os.OpenFile(filepath.Join(run, "app.stderr"), create, 0o666)
	if err != nil {
		logf("app.stderr: %v", err)
		return 1
	}
	env := make([]string, 0, len(plan.Env))
	for k, v := range plan.Env {
		env = append(env, k+"="+v)
	}
	pid := startRunner(plan, env, out, errf)
	until := monoNow() + plan.Timeout
	if pid > 0 {
		restAgain(restText(nil, restItem{'p', pid}, restItem{'t', int(min(max(1, math.Ceil(plan.Timeout)), math.MaxInt32))}),
			append([]string{"launch-worker"}, append(args, "--runner", strconv.Itoa(pid), "--until", strconv.FormatFloat(until, 'f', 3, 64),
				"--kind", plan.Kind, "--output-root", plan.OutputRoot)...), nil)
	}
	return runnerEnds(run, pid, until, plan.Kind, plan.OutputRoot)
}

// runnerEnds waits for the runner PID (0: it could not be started, which counts as ended with 2), no longer than UNTIL on the monotonic
// clock, and says how it ended.
func runnerEnds(run string, pid int, until float64, kind, outputRoot string) int {
	code, ok := 2, true
	if pid > 0 {
		if code, ok = waitPidfd(pid, time.Duration(max(0, until-monoNow())*float64(time.Second))); !ok {
			_ = syscall.Kill(-pid, syscall.SIGKILL)
			code, ok = waitPidfd(pid, 10*time.Second)
		}
	}
	if !ok {
		logf("the runner did not exit 10 s after SIGKILL")
		return 1
	}
	root := outputRoot + "/launch/r/"
	var paths []string
	// #1184 review: Python's read_text() fails on an unreadable or non-UTF-8 app.stdout before it writes completion.json
	b, err := readAppStdout(run)
	if err != nil {
		logf("%v", err)
		return 1
	}
	for _, line := range pySplitlines(string(b)) {
		if strings.HasPrefix(line, root) {
			paths = append(paths, line)
		}
	}
	var appRun any
	if len(paths) == 1 {
		appRun = paths[0]
	}
	keys := []string{"kind", "actual_native_exit", "app_run"}
	vals := []any{kind, code, appRun}
	if err := os.WriteFile(filepath.Join(run, "completion.json"), append(pyJSON(keys, vals, true), '\n'), 0o666); err != nil {
		logf("completion.json: %v", err)
		return 1
	}
	_, _ = os.Stdout.Write(append(pyJSON(keys, vals, false), '\n'))
	return 0
}

// startRunner starts the runner in its own session, with none of this process's other descriptors. 0: it cannot be started, and the
// app's stderr says why.
func startRunner(plan launchPlan, env []string, out, errf *os.File) int {
	_, _, _ = syscall.RawSyscall(sysCloseRange, 3, uintptr(^uint32(0)), closeRangeCloexec)
	stdin, err := os.Open(os.DevNull)
	if plan.Env["FROSTLINE_VIEW_CHANNEL"] == "1" {
		_ = stdin.Close()
		stdin, err = os.Stdin, nil
	}
	pid := 0
	if err == nil {
		if prog := lookPath(plan.Argv[0], plan.Env["PATH"]); prog == "" {
			err = syscall.ENOENT
		} else {
			pid, _, err = syscall.StartProcess(prog, plan.Argv, &syscall.ProcAttr{Env: env, Files: []uintptr{stdin.Fd(), out.Fd(), errf.Fd()}, Sys: &syscall.SysProcAttr{Setsid: true}})
		}
	}
	if err != nil {
		_, _ = fmt.Fprintf(errf, "frostline: %s: %v\n", plan.Argv[0], err)
	}
	_ = out.Close()
	_ = errf.Close()
	_ = stdin.Close()
	if err != nil {
		return 0
	}
	return pid
}

const ( // close_range(2), the same number on every machine
	sysCloseRange     = 436
	closeRangeCloexec = 4
)

// stopShaderService ends the Metal source compiler that worker.py started before it execed this worker (flmsl_service.start: our
// child, the leader of its own session) as flmsl_service.stop does: SIGTERM to the group, 5 s, SIGKILL. While it is not reaped its
// PID is nobody else's.
func stopShaderService(pid int) {
	var ws syscall.WaitStatus
	if p, err := syscall.Wait4(pid, &ws, syscall.WNOHANG, nil); p == pid || err != nil {
		return // it has ended, or it is no child of ours
	}
	_ = syscall.Kill(-pid, syscall.SIGTERM)
	if _, ended := waitPidfd(pid, 5*time.Second); !ended {
		_ = syscall.Kill(-pid, syscall.SIGKILL)
		_, _ = waitPidfd(pid, 5*time.Second)
	}
}

// readAppStdout is the first appStdoutCut bytes of the app's stdout (#2631: the app writes it, so its size is the app's choice),
// opened by openRegular's rules (#2605), refused when it is not UTF-8 as the Python worker's strict decode refuses it. Like the
// Python worker's incremental UTF-8 decoder, it leaves out a trailing sequence the cut made short, and a final ED A0..BF (a
// surrogate's first two bytes, which that decoder holds back too): the two workers answer alike (test_resident_worker).
func readAppStdout(run string) ([]byte, error) {
	path := filepath.Join(run, "app.stdout")
	fd, err := openRegular(path, syscall.O_RDONLY)
	if err != nil {
		return nil, fmt.Errorf("app.stdout: %w", err)
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	b, err := io.ReadAll(io.LimitReader(f, appStdoutCut))
	if err != nil {
		return nil, fmt.Errorf("app.stdout: %w", err)
	}
	if n := len(b); n >= 2 && b[n-2] == 0xED && b[n-1] >= 0xA0 && b[n-1] <= 0xBF {
		b = b[:n-2]
	} else {
		for k := 1; k <= utf8.UTFMax-1 && k <= len(b); k++ {
			if utf8.RuneStart(b[len(b)-k]) {
				if !utf8.FullRune(b[len(b)-k:]) {
					b = b[:len(b)-k]
				}
				break
			}
		}
	}
	if !utf8.Valid(b) {
		return nil, fmt.Errorf("app.stdout is not UTF-8")
	}
	return b, nil
}
