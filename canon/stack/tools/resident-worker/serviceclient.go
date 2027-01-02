package main

// The clients of the namespace service that a device's start needs, without a Python for each: `launch supervise` and `launch tree`
// (frostline_launch.py, whose wait launch-wait has been already), `mount` (frostline_mount.py, a launch's own folders) and `view`
// (frostline_tree.py, the runner's request to its supervisor). Each says what the Python says and ends as it ends. They do the one
// case that a start is: whatever else there is to do or to say (a wrong argument, a wait in line, a refusal, a service that cannot be
// reached) is the Python's, which is started in place with the same arguments and asks for itself. Nothing is decided here: who may
// ask for what is the service's to say.

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"
)

const (
	spawnFrame    = 256 << 10 // frostline_nsproto.SPAWN_FRAME
	serviceAnswer = 60 * time.Second
)

// Variables, not constants: a test's build names a service of its own (-X).
var (
	nsdSocket     = "/run/frostline-nsd/nsd.sock" // frostline_nsproto.SOCKET
	accountRecord = "/etc/frostline/userns.json"  // frostline_launch.RECORD
)

// toolsDir is the folder of the kit's tools, where this program is one: Python's is found the same way (realpath of the file).
func toolsDir() (string, error) {
	exe, err := os.Readlink("/proc/self/exe")
	return filepath.Dir(exe), err
}

// inPython goes on as the Python that has done this so far: same PID, same descriptors, same arguments.
func inPython(argv ...string) int {
	if len(argv) == 0 {
		return 2
	}
	err := syscall.Exec(argv[0], argv, os.Environ())
	fmt.Fprintf(os.Stderr, "frostline-launch: %s: %v\n", argv[0], err)
	return 2
}

// launchMain is `supervise` or `tree` and nothing else: a device's supervisor starts this program for its tree, and what it falls back to
// is the same operation of the launcher beside this very program, whatever the arguments say.
func launchMain(args []string) int {
	if len(args) == 0 || args[0] != "supervise" && args[0] != "tree" {
		return usage()
	}
	if firstOfUnit() {
		startHidden()
	}
	tools, err := toolsDir()
	if err != nil {
		return treeFailed(err.Error())
	}
	defaultActions()
	if fd, ok := spawned(tools, args); ok {
		restAgain(restText(numbersOf(launchStops), restItem{'f', fd}), []string{"launch-wait", strconv.Itoa(fd)}, nil, fd)
		return waitForEnd(fd) // a build without a rest
	}
	return inPython(append([]string{filepath.Join(tools, "frostline_launch.py")}, args...)...)
}

func numbersOf(signals []os.Signal) []syscall.Signal {
	out := make([]syscall.Signal, 0, len(signals))
	for _, s := range signals {
		if n, ok := s.(syscall.Signal); ok {
			out = append(out, n)
		}
	}
	return out
}

// waitForEnd is launch-wait in this same process.
func waitForEnd(fd int) int {
	listenForStops()
	return launchWaitMain([]string{strconv.Itoa(fd)})
}

// spawned asks the service for the process of ARGS: the connection, once it has started. The connection is that process's handle.
func spawned(tools string, args []string) (int, bool) {
	request, ok := spawnRequest(args)
	if !ok {
		return -1, false
	}
	cwd, err := os.Getwd()
	if err != nil {
		return -1, false
	}
	env := map[string]string{}
	for _, entry := range os.Environ() {
		if name, value, found := strings.Cut(entry, "="); found {
			if _, twice := env[name]; !twice {
				env[name] = value
			}
		}
	}
	request["op"], request["env"], request["cwd_hint"], request["nfds"] = "spawn", env, cwd, 0
	fd, answer, err := ask(tools, request, spawnFrame, 0, 1, 2)
	if err != nil {
		return -1, false
	}
	if answer["ok"] != true || answer["queued"] != nil {
		_ = syscall.Close(fd)
		return -1, false
	}
	return fd, true
}

// The options of `supervise` that a start has (frostline_launch.op_supervise). One with a wait in line is not among them.
var superviseOptions = map[string]bool{"cwd": true, "stdout": true, "stderr": true, "device": true, "reserve": true, "grant": true}

var byteCount = regexp.MustCompile(`^[0-9]{1,15}$`)

// spawnRequest is what frostline_launch.py asks for ARGS; false for what it would refuse, and for all that is not a plain start.
func spawnRequest(args []string) (map[string]any, bool) {
	if len(args) == 0 {
		return nil, false
	}
	switch kind, args := args[0], args[1:]; kind {
	case "supervise":
		request := map[string]any{"kind": kind}
		for ; len(args) >= 2 && args[0] != "--"; args = args[2:] {
			name, value := strings.TrimPrefix(args[0], "--"), args[1]
			switch {
			case !strings.HasPrefix(args[0], "--") || !superviseOptions[name]:
				return nil, false
			case (name == "cwd" || name == "stdout" || name == "stderr") && !strings.HasPrefix(value, "/"):
				return nil, false
			case name == "reserve": // BYTES or BYTES:uncached
				bytes, cache, _ := strings.Cut(value, ":")
				n, err := strconv.ParseInt(bytes, 10, 64)
				if err != nil || !byteCount.MatchString(bytes) {
					return nil, false
				}
				request[name] = n
				if cache == "uncached" {
					request["uncached"] = true
				}
			default:
				request[name] = value
			}
		}
		if len(args) == 0 || args[0] != "--" {
			return nil, false
		}
		request["argv"] = args[1:]
		return request, true
	case "tree":
		request, env := map[string]any{"kind": kind}, map[string]string{}
		if len(args) > 0 && args[0] == "--own-localhost" {
			request["localhost"], args = "own", args[1:]
		}
		for ; len(args) >= 2 && args[0] == "--env"; args = args[2:] {
			name, value, found := strings.Cut(args[1], "=")
			if !found || name == "" {
				return nil, false
			}
			env[name] = value
		}
		if len(args) < 2 || args[0] != "--" {
			return nil, false
		}
		request["argv"], request["tree_env"] = args[1:], env
		return request, true
	}
	return nil, false
}

// ask sends the service one REQUEST with the descriptors FDS and reads its answer. The connection stays open and waits as long as
// it takes from here on.
func ask(tools string, request map[string]any, most int, fds ...int) (int, map[string]any, error) {
	request["v"], request["kit"] = 1, filepath.Dir(filepath.Dir(tools))
	body, err := asJSON(request)
	if err != nil {
		return -1, nil, err
	}
	if len(body) > most {
		return -1, nil, errors.New("message too large")
	}
	fd, err := syscall.Socket(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return -1, nil, err
	}
	answer, err := exchange(fd, append(binary.BigEndian.AppendUint32(nil, uint32(len(body))), body...), fds) //nolint:gosec // G115: at most 256 KiB
	if err != nil {
		_ = syscall.Close(fd)
		return -1, nil, err
	}
	return fd, answer, nil
}

func exchange(fd int, message []byte, fds []int) (map[string]any, error) {
	if err := waitsFor(fd, serviceAnswer); err != nil {
		return nil, err
	}
	if err := again(func() error { return syscall.Connect(fd, &syscall.SockaddrUnix{Name: nsdSocket}) }); err != nil {
		return nil, err
	}
	var rights []byte
	if len(fds) > 0 {
		rights = syscall.UnixRights(fds...)
	}
	sent := 0
	if err := again(func() (err error) {
		sent, err = syscall.SendmsgN(fd, message, rights, nil, syscall.MSG_NOSIGNAL)
		return
	}); err != nil {
		return nil, err
	}
	line := rawConn(fd)
	if _, err := line.Write(message[sent:]); err != nil {
		return nil, err
	}
	answer, err := readEnd(line)
	if err != nil {
		return nil, err
	}
	return answer, waitsFor(fd, 0)
}

// waitsFor bounds each wait on the socket FD, 0 for one without an end.
func waitsFor(fd int, limit time.Duration) error {
	tv := syscall.NsecToTimeval(int64(limit))
	return errors.Join(syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &tv),
		syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_SNDTIMEO, &tv))
}

// again repeats a system call that a signal cut short: the runtime's own come at any time, and a socket with a time limit starts
// nothing again by itself.
func again(call func() error) error {
	for {
		if err := call(); err != syscall.EINTR { //nolint:errorlint // a raw system call's errno
			return err
		}
	}
}

// rawConn reads and writes a blocking socket whose descriptor goes on to another program: an os.File would close it with itself.
type rawConn int

func (c rawConn) Read(p []byte) (n int, err error) {
	err = again(func() (err error) { n, err = syscall.Read(int(c), p); return })
	if err != nil {
		return 0, err
	}
	if n == 0 && len(p) > 0 {
		return 0, io.EOF
	}
	return n, nil
}

func (c rawConn) Write(p []byte) (int, error) {
	done := 0
	for done < len(p) {
		n := 0
		if err := again(func() (err error) {
			n, err = syscall.SendmsgN(int(c), p[done:], nil, nil, syscall.MSG_NOSIGNAL)
			return
		}); err != nil {
			return done, err
		}
		done += n
	}
	return done, nil
}

// asJSON is V in JSON, or an error when a text in it is not UTF-8: a name may hold any bytes, Python carries them and Go's JSON
// would change them.
func asJSON(v any) ([]byte, error) {
	if !allUTF8(v) {
		return nil, errors.New("not UTF-8")
	}
	var b bytes.Buffer
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	err := e.Encode(v)
	return bytes.TrimSuffix(b.Bytes(), []byte("\n")), err
}

func allUTF8(v any) bool {
	switch v := v.(type) {
	case string:
		return utf8.ValidString(v)
	case []string:
		for _, s := range v {
			if !utf8.ValidString(s) {
				return false
			}
		}
	case map[string]string:
		for k, s := range v {
			if !utf8.ValidString(k) || !utf8.ValidString(s) {
				return false
			}
		}
	case map[string]any:
		for k, x := range v {
			if !utf8.ValidString(k) || !allUTF8(x) {
				return false
			}
		}
	}
	return true
}

// mountMain ARGV: one of the mount verbs inside the account's namespace (frostline_launch.mount_client).
func mountMain(args []string) int {
	tools, err := toolsDir()
	if err != nil {
		return treeFailed(err.Error())
	}
	if len(args) > 0 && os.Geteuid() != 0 && insideNamespace() {
		if fd, answer, err := ask(tools, map[string]any{"op": "mount", "argv": args}, maxFrame); err == nil {
			_ = syscall.Close(fd)
			if code, ok := answer["rc"].(float64); ok && answer["ok"] == true {
				sayLine(answer["err"])
				return int(code)
			}
		}
	}
	return inPython(append([]string{treePython, "-B", filepath.Join(tools, "frostline_mount.py")}, args...)...)
}

func insideNamespace() bool {
	record, err := os.ReadFile(accountRecord)
	if err != nil {
		return false
	}
	var of struct {
		UID *int `json:"uid"`
	}
	return json.Unmarshal(record, &of) == nil && of.UID != nil && *of.UID == os.Getuid()
}

func sayLine(text any) {
	if s, _ := text.(string); s != "" {
		fmt.Fprintln(os.Stderr, strings.TrimSuffix(s, "\n"))
	}
}

// viewMain ARGV: the runner's request for a mount of its view, to the supervisor at the other end of descriptor 0
// (frostline_tree.py view).
func viewMain(args []string) int {
	request, err := asJSON(args)
	if err != nil {
		return treeFailed(err.Error())
	}
	if len(request) > requestLimit {
		return treeFailed("launch request is too large")
	}
	if err := again(func() error { return syscall.Sendmsg(0, request, nil, nil, syscall.MSG_NOSIGNAL) }); err != nil {
		return treeFailed(err.Error())
	}
	data, n, flags := make([]byte, requestLimit), 0, 0
	err = again(func() (err error) {
		n, _, flags, _, err = syscall.Recvmsg(0, data, nil, syscall.MSG_CMSG_CLOEXEC)
		return
	})
	var answer []any
	switch {
	case err != nil:
		return treeFailed(err.Error())
	case n == 0:
		return treeFailed("launch channel closed")
	case flags&(syscall.MSG_TRUNC|syscall.MSG_CTRUNC) != 0:
		return treeFailed("launch request has the wrong size or descriptor count")
	case json.Unmarshal(data[:n], &answer) != nil || len(answer) != 2:
		return treeFailed("the supervisor's answer is not one")
	}
	code, ok := answer[0].(float64)
	if !ok {
		return treeFailed("the supervisor's answer is not one")
	}
	if text, _ := answer[1].(string); text != "" {
		fmt.Fprintln(os.Stderr, text)
	}
	return int(code)
}
