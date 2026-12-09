package main

// The device control server (replaces frostline_ctrl_sock.Server): one endpoint per device session under
// STATE/control-socket/<sha256(key)[:24]>.sock, mode 0600, in a 0700 directory of the service user. Only a native peer of
// the service uid gets in: kernel credentials, no NoNewPrivs on any thread, a live pidfd. Peers are authenticated before
// anything is reserved; MAX_CLIENTS connections, MAX_PER_PEER per process; observer and tap calls hold one of MAX_WORK
// slots per device (WORK_WAIT, then a typed busy) and run under one CALL_BUDGET deadline; shutdown cancels and drains.

import (
	"bufio"
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

// ctrlStaleAge: an endpoint changed (bound, chmod) this recently may belong to a supervisor still starting. A var so
// tests can reach the reclaim path; ctime cannot be set back.
var ctrlStaleAge = 30 * time.Second

// Settable by tests only: the per-frame idle timeout, the stale endpoints removed per start, and the uid a peer must have
// (the service user: this process's euid).
var (
	ctrlIdleTimeout = 5 * time.Second
	ctrlStaleRemove = 16
	ctrlPeerUID     = os.Geteuid
)

const (
	ctrlMaxClients   = 8
	ctrlMaxPerPeer   = 5
	ctrlMaxWork      = 2
	ctrlWorkWait     = 3 * time.Second
	ctrlCallBudget   = 25 * time.Second
	ctrlDrainTimeout = 3 * time.Second
	ctrlStaleScan    = 64
	soPeerPidfd      = 77
)

// ctrlDispatch runs one observer or tap call: deadline covers every lock wait and mailbox search; cancelled turns true
// when the server stops.
type ctrlDispatch func(method string, p map[string]json.RawMessage, deadline time.Time, cancelled func() bool) (map[string]any, error)

type ctrlServer struct {
	dispatch ctrlDispatch
	sample   func() (uint64, bool) // the activity count now (present_wait), or false: none
	tick     func() *tickWatch     // a watch on the file DisplayHost writes after each count bump (present_wait), or nil: poll
	ln       *net.UnixListener
	conns    map[net.Conn]int32 // connection -> peer pid
	work     chan struct{}
	cancel   chan struct{}
	session  string
	dirFd    int
	name     string
	owned    syscall.Stat_t
	wg       sync.WaitGroup
	mu       sync.Mutex
	uid      int
	closed   bool
}

func ctrlEndpointName(key string) string {
	sum := sha256.Sum256([]byte(key))
	return hex.EncodeToString(sum[:])[:24] + ".sock"
}

// openDirNoFollow anchors an absolute directory without following any symlink component.
func openDirNoFollow(path string) (int, error) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return -1, errors.New("expected an absolute directory")
	}
	fd, err := syscall.Open("/", oPath|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	for _, c := range splitPath(path) {
		next, err := syscall.Openat(fd, c, oPath|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
		_ = syscall.Close(fd)
		if err != nil {
			return -1, err
		}
		fd = next
	}
	return fd, nil
}

func splitPath(p string) []string {
	var out []string
	for _, c := range bytes.Split([]byte(p), []byte("/")) {
		if len(c) > 0 {
			out = append(out, string(c))
		}
	}
	return out
}

func fdPath(fd int) string { return "/proc/self/fd/" + strconv.Itoa(fd) }

// startCtrlServer publishes the endpoint for key under socketRoot/control-socket (the state root: one directory that
// nsguard hides from every guarded tree) and serves until close.
func startCtrlServer(socketRoot, key, session string, dispatch ctrlDispatch, sample func() (uint64, bool), tick func() *tickWatch) (*ctrlServer, error) {
	if !kernelHasPeerPidfd() {
		return nil, errors.New("the kernel has no SO_PEERPIDFD")
	}
	// A supervisor an extension started inherits NoNewPrivs (frostline_ext.py): every client refuses such a server, so an
	// endpoint would only tell a native peer about a listener nothing can use (review of #1135).
	if selfNoNewPrivs() {
		return nil, errors.New("this supervisor runs with NoNewPrivs")
	}
	parent, err := openDirNoFollow(filepath.Clean(socketRoot))
	if err != nil {
		return nil, fmt.Errorf("state directory: %w", err)
	}
	defer func() { _ = syscall.Close(parent) }()
	if err := syscall.Mkdirat(parent, "control-socket", 0o700); err != nil && !errors.Is(err, syscall.EEXIST) {
		return nil, err
	}
	dirFd, err := syscall.Openat(parent, "control-socket", oPath|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	var st syscall.Stat_t
	if err := syscall.Fstat(dirFd, &st); err != nil || int(st.Uid) != os.Geteuid() || st.Mode&0o7777 != 0o700 {
		_ = syscall.Close(dirFd)
		return nil, errors.New("control socket directory must be owned by the service user and mode 0700")
	}
	s := &ctrlServer{dispatch: dispatch, sample: sample, tick: tick, conns: map[net.Conn]int32{}, work: make(chan struct{}, ctrlMaxWork),
		cancel: make(chan struct{}), session: session, dirFd: dirFd, name: ctrlEndpointName(key), uid: ctrlPeerUID()}
	address := fdPath(dirFd) + "/" + s.name
	if len(address) > 107 {
		_ = syscall.Close(dirFd)
		return nil, errors.New("control socket address exceeds Linux sun_path")
	}
	s.reclaimStale()
	ln, err := s.bindEndpoint(address)
	if err != nil {
		_ = syscall.Close(dirFd)
		return nil, err
	}
	s.ln = ln
	s.wg.Add(1)
	go s.accept()
	return s, nil
}

// bindEndpoint publishes the endpoint so that its name can only ever refer to this listener's inode, already 0600
// (REVIEW-1422 M3, VERIFY-1422 M3):
//  1. bind under a private random name in the 0700 directory and open that name O_PATH;
//  2. listen, and prove the opened inode is this socket: a connection made through the descriptor must arrive here;
//  3. set the mode through the descriptor;
//  4. link the public name to that descriptor's inode (linkat, never by a pathname that could have been swapped), and
//     remove the private name.
//
// SO_PASSCRED is set before listen, so every accepted connection carries each frame's sender.
func (s *ctrlServer) bindEndpoint(_ string) (*net.UnixListener, error) {
	var rnd [8]byte
	if _, err := rand.Read(rnd[:]); err != nil {
		return nil, err
	}
	tmp := "." + hex.EncodeToString(rnd[:]) + ".tmp"
	fd, err := syscall.Socket(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	node := -1
	fail := func(e error) error {
		_ = syscall.Close(fd)
		if node >= 0 {
			_ = syscall.Close(node)
		}
		s.unlinkName(tmp)
		return e
	}
	if err := syscall.SetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_PASSCRED, 1); err != nil {
		return nil, fail(err)
	}
	if err := syscall.Bind(fd, &syscall.SockaddrUnix{Name: fdPath(s.dirFd) + "/" + tmp}); err != nil {
		return nil, fail(err)
	}
	if bindHook != nil {
		bindHook(tmp)
	}
	if node, err = syscall.Openat(s.dirFd, tmp, oPath|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0); err != nil {
		return nil, fail(errors.New("control socket was replaced during startup"))
	}
	if err := syscall.Fstat(node, &s.owned); err != nil || s.owned.Mode&syscall.S_IFMT != syscall.S_IFSOCK {
		return nil, fail(errors.New("control socket was replaced during startup"))
	}
	if err := syscall.Listen(fd, ctrlMaxClients); err != nil {
		return nil, fail(err)
	}
	if !ownsInode(fd, node) {
		return nil, fail(errors.New("control socket was replaced during startup"))
	}
	if err := syscall.Chmod(fdPath(node), 0o600); err != nil { // the inode the descriptor holds
		return nil, fail(err)
	}
	if err := linkAt(fdPath(node), s.dirFd, s.name); err != nil { // EEXIST leaves a foreign entry alone
		return nil, fail(err)
	}
	_ = syscall.Close(node)
	node = -1
	s.unlinkName(tmp)
	f := os.NewFile(uintptr(fd), "control-socket")
	defer func() { _ = f.Close() }()
	l, err := net.FileListener(f)
	if err != nil {
		s.unlink()
		return nil, err
	}
	ul, ok := l.(*net.UnixListener)
	if !ok {
		_ = l.Close()
		s.unlink()
		return nil, errors.New("control socket is not a unix listener")
	}
	ul.SetUnlinkOnClose(false)
	return ul, nil
}

// ownsInode: a connection made through node (an O_PATH descriptor of the bound name) arrives at the listening socket
// fd, so node is fd's inode.
func ownsInode(fd, node int) bool {
	c, err := syscall.Socket(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC|syscall.SOCK_NONBLOCK, 0)
	if err != nil {
		return false
	}
	defer func() { _ = syscall.Close(c) }()
	if err := syscall.Connect(c, &syscall.SockaddrUnix{Name: fdPath(node)}); err != nil {
		return false
	}
	if err := syscall.SetNonblock(fd, true); err != nil {
		return false
	}
	defer func() { _ = syscall.SetNonblock(fd, false) }()
	a, _, err := syscall.Accept4(fd, syscall.SOCK_CLOEXEC)
	if err != nil {
		return false // nothing arrived here: the name was another socket
	}
	_ = syscall.Close(a)
	return true
}

// linkAt makes dirfd/name another name for the inode behind path (a /proc/self/fd magic link), following it.
func linkAt(path string, dirfd int, name string) error {
	p, err := syscall.BytePtrFromString(path)
	if err != nil {
		return err
	}
	n, err := syscall.BytePtrFromString(name)
	if err != nil {
		return err
	}
	const atSymlinkFollow = 0x400
	atFdcwd := -100 // AT_FDCWD
	_, _, e := syscall.Syscall6(syscall.SYS_LINKAT, uintptr(atFdcwd), uintptr(unsafe.Pointer(p)), uintptr(dirfd),
		uintptr(unsafe.Pointer(n)), atSymlinkFollow, 0)
	if e != 0 {
		return e
	}
	return nil
}

// unlinkName removes name only while it is still this server's inode.
func (s *ctrlServer) unlinkName(name string) {
	var cur syscall.Stat_t
	if lstatAt(s.dirFd, name, &cur) == nil && cur.Dev == s.owned.Dev && cur.Ino == s.owned.Ino {
		_ = syscall.Unlinkat(s.dirFd, name)
	}
}

// bindHook (tests) runs between bind (of the private name, passed) and opening that name.
var bindHook func(tmp string)

const (
	oPath = 0x200000 // O_PATH on linux/arm64 and linux/amd64
)

func kernelHasPeerPidfd() bool {
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return false
	}
	defer func() { _ = syscall.Close(fds[0]) }()
	defer func() { _ = syscall.Close(fds[1]) }()
	pfd, err := getPeerPidfd(fds[0])
	if err != nil {
		return false
	}
	_ = syscall.Close(pfd)
	return true
}

func getPeerPidfd(fd int) (int, error) {
	var v int32 = -1
	size := uint32(4)
	_, _, e := syscall.Syscall6(syscall.SYS_GETSOCKOPT, uintptr(fd), syscall.SOL_SOCKET, soPeerPidfd,
		uintptr(unsafe.Pointer(&v)), uintptr(unsafe.Pointer(&size)), 0)
	if e != 0 {
		return -1, e
	}
	return int(v), nil
}

// unlink removes the endpoint only when it is still the socket this server bound.
func (s *ctrlServer) unlink() {
	var cur syscall.Stat_t
	if lstatAt(s.dirFd, s.name, &cur) == nil && cur.Dev == s.owned.Dev && cur.Ino == s.owned.Ino {
		_ = syscall.Unlinkat(s.dirFd, s.name)
	}
}

// reclaimStale removes endpoints of supervisors that died hard: only this user's 0600 sockets named like an endpoint,
// older than ctrlStaleAge, that refuse a connection; bounded per start.
func (s *ctrlServer) reclaimStale() {
	names := readNamesCapped(fdPath(s.dirFd), ctrlScanNames)
	sort.Strings(names)
	examined, removed := 0, 0
	for _, n := range names {
		if examined >= ctrlStaleScan || removed >= ctrlStaleRemove {
			break
		}
		if n == s.name || !endpointName(n) {
			continue
		}
		examined++
		var st syscall.Stat_t
		if lstatAt(s.dirFd, n, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFSOCK ||
			int(st.Uid) != s.uid || st.Mode&0o7777 != 0o600 {
			continue
		}
		newest := max(st.Mtim.Nano(), st.Ctim.Nano())
		if time.Since(time.Unix(0, newest)) < ctrlStaleAge {
			continue
		}
		c, err := (&net.Dialer{Timeout: 200 * time.Millisecond}).DialContext(context.Background(), "unix", fdPath(s.dirFd)+"/"+n) // = net.DialTimeout
		if err == nil {
			_ = c.Close() // a listener answered: live
			continue
		}
		if !errors.Is(err, syscall.ECONNREFUSED) {
			continue // busy or unknown: not ours to judge
		}
		var again syscall.Stat_t
		if lstatAt(s.dirFd, n, &again) == nil && again.Ino == st.Ino && again.Dev == st.Dev {
			if syscall.Unlinkat(s.dirFd, n) == nil {
				removed++
			}
		}
	}
}

// endpointName: a published endpoint (<24 hex>.sock) or a private name a server died holding (.<16 hex>.tmp).
func endpointName(n string) bool {
	switch {
	case len(n) == 29 && strings.HasSuffix(n, ".sock"):
		return isHex(n[:24])
	case len(n) == 21 && n[0] == '.' && strings.HasSuffix(n, ".tmp"):
		return isHex(n[1:17])
	}
	return false
}

// ctrlScanNames bounds every directory enumeration (endpoint reclaim, context rows): a directory with more entries is read
// only this far (REVIEW-1422 M5).
var ctrlScanNames = 4096

// readNamesCapped returns at most max names of dir, read in batches (never the whole directory at once).
func readNamesCapped(dir string, limit int) []string {
	f, err := os.Open(dir)
	if err != nil {
		return nil
	}
	defer func() { _ = f.Close() }()
	var out []string
	for len(out) < limit {
		batch, err := f.Readdirnames(min(256, limit-len(out)))
		out = append(out, batch...)
		if err != nil || len(batch) == 0 {
			break
		}
	}
	return out
}

func isHex(s string) bool {
	for _, c := range s {
		if (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return false
		}
	}
	return true
}

// verifyPeer: the peer is this service user, a native process (no NoNewPrivs on any thread, every thread's status
// readable), not in a device app's cgroup, and still alive after the checks (its pidfd polled last, so the pid could not
// have been reused meanwhile). It returns the peer's pid and its pidfd, which the connection keeps: every frame must
// come from that process while it lives (REVIEW-1422 M1).
func (s *ctrlServer) verifyPeer(c *net.UnixConn) (int32, int, bool) {
	raw, err := c.SyscallConn()
	if err != nil {
		return 0, -1, false
	}
	var pid int32
	pfd := -1
	_ = raw.Control(func(fd uintptr) {
		cred, err := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
		if err != nil || int(cred.Uid) != s.uid || cred.Pid <= 0 {
			return
		}
		p, err := getPeerPidfd(int(fd))
		if err != nil {
			return
		}
		if !nativeProcess(int(cred.Pid)) || inAppCgroup(int(cred.Pid)) || pidfdExited(p) {
			_ = syscall.Close(p)
			return
		}
		pid, pfd = cred.Pid, p
	})
	return pid, pfd, pfd >= 0
}

// procRoot is /proc (tests point it at a fixture).
var procRoot = "/proc"

// nativeProcess: every thread of pid has NoNewPrivs 0 (a Landlocked device process inherits 1). It fails closed
// (VERIFY-1422 M1, CTRL-SPEC.md "Peers"): an enumeration or read error, a task list at the cap (possibly truncated), or a
// status that is missing its NoNewPrivs line, cut off or not 0 refuses at once. A thread that ended during the
// inspection, or a list that changed between the enumerations, makes that inspection unstable: up to 5 inspections, and
// only a complete, stable, native one admits.
func nativeProcess(pid int) bool {
	// A peer that is starting or ending threads can show a changing list: up to 5 whole inspections, and only a complete,
	// stable, native one admits (an unstable list on every try still refuses).
	for attempt := range 5 {
		switch inspectThreads(pid) {
		case threadsNative:
			return true
		case threadsRefused:
			return false // never inspected again
		}
		if retryHook != nil {
			retryHook(attempt)
		}
		time.Sleep(2 * time.Millisecond)
	}
	return false
}

// selfNoNewPrivs: this process carries NoNewPrivs (an extension-started supervisor inherits it on every thread).
func selfNoNewPrivs() bool {
	r, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 39, 0, 0, 0, 0, 0) // PR_GET_NO_NEW_PRIVS
	return e != 0 || r != 0
}

const (
	threadsNative = iota
	threadsRefused
	threadsUnstable
)

// inspectThreads is one inspection: refused on any read error, a list at the cap, a non-native or cut-off status;
// unstable when the task list changed between the enumerations around the status reads.
func inspectThreads(pid int) int {
	dir := procRoot + "/" + strconv.Itoa(pid) + "/task"
	before, err := listTasks(dir)
	if err != nil {
		return threadsRefused
	}
	for _, t := range before {
		b, err := os.ReadFile(dir + "/" + t + "/status")
		if err != nil {
			if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ESRCH) {
				return threadsUnstable // a thread ended meanwhile: inspect again
			}
			return threadsRefused
		}
		i := bytes.Index(b, []byte("\nNoNewPrivs:"))
		if i < 0 {
			return threadsRefused
		}
		line := b[i+len("\nNoNewPrivs:"):]
		j := bytes.IndexByte(line, '\n')
		if j < 0 {
			return threadsRefused // a short read: the line is not whole
		}
		if string(bytes.TrimSpace(line[:j])) != "0" {
			return threadsRefused
		}
	}
	if taskHook != nil {
		taskHook()
	}
	after, err := listTasks(dir)
	if err != nil {
		return threadsRefused
	}
	if len(after) != len(before) {
		return threadsUnstable
	}
	for i := range after {
		if after[i] != before[i] {
			return threadsUnstable
		}
	}
	return threadsNative
}

// ctrlMaxThreads bounds a peer's task list; a peer with more threads is refused (its list could not be read whole).
var (
	ctrlMaxThreads = 4096
	taskHook       func()            // tests: runs between the status reads and the second enumeration
	retryHook      func(attempt int) // tests: runs after an unstable inspection, before the next
)

// listTasks is the complete, sorted task list of dir, or an error (a read error, or a list at the cap).
func listTasks(dir string) ([]string, error) {
	f, err := os.Open(dir)
	if err != nil {
		return nil, err
	}
	defer func() { _ = f.Close() }()
	var out []string
	for {
		batch, err := f.Readdirnames(256)
		out = append(out, batch...)
		if len(out) >= ctrlMaxThreads {
			return nil, errors.New("too many threads to inspect")
		}
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, err
		}
	}
	if len(out) == 0 {
		return nil, errors.New("no threads")
	}
	sort.Strings(out)
	return out, nil
}

// inAppCgroup: the process runs in a device app's cgroup (ios-linux-app-*), or its cgroup cannot be read (fail closed).
func inAppCgroup(pid int) bool {
	b, err := os.ReadFile(procRoot + "/" + strconv.Itoa(pid) + "/cgroup")
	if err != nil {
		return true
	}
	return bytes.Contains(b, []byte("ios-linux-app-"))
}

func pidfdExited(pfd int) bool {
	type pollFd struct {
		fd             int32
		events, revent int16
	}
	for {
		fds := []pollFd{{fd: int32(pfd), events: 1}}
		ts := syscall.Timespec{}
		n, _, e := syscall.Syscall6(syscall.SYS_PPOLL, uintptr(unsafe.Pointer(&fds[0])), 1, uintptr(unsafe.Pointer(&ts)), 0, 0, 0) //nolint:gosec // G602: fds has one element
		if e == syscall.EINTR {
			continue
		}
		return e != 0 || n > 0
	}
}

func (s *ctrlServer) accept() {
	defer s.wg.Done()
	defer func() {
		if r := recover(); r != nil { // the device's supervisor outlives a control server fault
			logf("control socket accept failed: %v", r)
			_ = s.ln.Close()
		}
	}()
	for {
		c, err := s.ln.AcceptUnix()
		if err != nil {
			return
		}
		// Authenticate before anything is reserved: a refused peer costs a close().
		pid, pfd, ok := s.verifyPeer(c)
		if !ok {
			_ = c.Close()
			continue
		}
		s.mu.Lock()
		per := 0
		for _, p := range s.conns {
			if p == pid {
				per++
			}
		}
		if s.closed || len(s.conns) >= ctrlMaxClients || per >= ctrlMaxPerPeer {
			s.mu.Unlock()
			_ = syscall.Close(pfd)
			_ = c.Close()
			continue
		}
		s.conns[c] = pid
		s.wg.Add(1)
		s.mu.Unlock()
		go s.serve(c, pid, pfd)
	}
}

func (s *ctrlServer) cancelled() bool {
	select {
	case <-s.cancel:
		return true
	default:
		return false
	}
}

func (s *ctrlServer) serve(c *net.UnixConn, pid int32, pfd int) {
	defer s.wg.Done()
	defer func() { _ = recover() }() // one connection's fault closes that connection only
	defer func() {
		s.mu.Lock()
		delete(s.conns, c)
		s.mu.Unlock()
		_ = c.Close()
		_ = syscall.Close(pfd)
	}()
	in := &senderConn{UnixConn: c, pid: pid, uid: uint32(s.uid), pfd: pfd}
	var last int64
	for !s.cancelled() {
		body, err := readFrame(in, ctrlMaxPlanRequest, time.Now().Add(ctrlIdleTimeout))
		if err != nil {
			return
		}
		req, err := parseRequest(body)
		if err != nil || req.ID <= last || len(body) > ctrlMaxRequest && req.Method != "plan" { // ids increase (REVIEW-1422 L2)
			return
		}
		last = req.ID
		rep := s.reply(req)
		out, err := frame(rep, ctrlMaxResponse)
		if err == nil {
			if err = c.SetWriteDeadline(time.Now().Add(ctrlIdleTimeout)); err == nil {
				err = writeReply(c, out, rep.fd)
			}
		}
		if rep.fd >= 0 {
			_ = syscall.Close(rep.fd) // sent (the peer holds its own copy) or not: ours is done
		}
		if err != nil {
			return
		}
	}
}

// senderConn reads only bytes the accepted peer itself wrote: each read carries the kernel's SCM_CREDENTIALS of its
// writer (SO_PASSCRED on the listener), which must be the peer's pid and uid, and the peer's pidfd (opened at accept)
// must still be live. A connection handed to another process stops at its first frame (REVIEW-1422 M1).
type senderConn struct {
	*net.UnixConn
	pid int32
	uid uint32
	pfd int
}

func (c *senderConn) Read(p []byte) (int, error) {
	oob := make([]byte, syscall.CmsgSpace(syscall.SizeofUcred))
	n, oobn, _, _, err := c.ReadMsgUnix(p, oob)
	if n == 0 {
		return n, err
	}
	msgs, perr := syscall.ParseSocketControlMessage(oob[:oobn])
	if perr != nil || len(msgs) != 1 {
		return 0, errors.New("a frame without its sender's credentials")
	}
	cred, perr := syscall.ParseUnixCredentials(&msgs[0])
	if perr != nil || cred.Pid != c.pid || cred.Uid != c.uid || pidfdExited(c.pfd) {
		return 0, errors.New("a frame from another process than the peer")
	}
	return n, err
}

// writeReply writes one framed reply; a descriptor goes with its first byte (SCM_RIGHTS).
func writeReply(c *net.UnixConn, out []byte, fd int) error {
	if fd >= 0 {
		n, _, err := c.WriteMsgUnix(out[:1], syscall.UnixRights(fd), nil)
		if err != nil || n != 1 {
			return errors.New("the reply's descriptor was not sent")
		}
		out = out[1:]
	}
	_, err := c.Write(out)
	return err
}

type ctrlReply struct {
	fd      int            // a descriptor sent with the reply's first byte (SCM_RIGHTS), or -1
	Result  map[string]any `json:"result,omitempty"`
	Error   *ctrlError     `json:"error,omitempty"`
	JSONRPC string         `json:"jsonrpc"`
	ID      int64          `json:"id"`
}

func (s *ctrlServer) reply(req *ctrlRequest) (out ctrlReply) {
	out = ctrlReply{JSONRPC: "2.0", ID: req.ID, fd: -1}
	defer func() {
		if r := recover(); r != nil { // an adapter error never takes the other clients down
			out.Result, out.Error = nil, cfail("internal", "device dispatcher failed", nil)
		}
		if out.Result != nil {
			if checkResult(req.Method, out.Result) != nil {
				out.Result, out.Error = nil, cfail("internal", "device reply exceeded the protocol limits", nil)
			} else if b, err := frame(out, ctrlMaxResponse); err != nil || len(b) == 0 {
				out.Result, out.Error = nil, cfail("internal", "device reply exceeded the protocol limits", nil)
			}
		}
		if out.fd >= 0 && out.Result == nil { // a refusal never carries a descriptor
			_ = syscall.Close(out.fd)
			out.fd = -1
		}
	}()
	var result map[string]any
	var err error
	deadline := time.Now().Add(callBudget(req)) // one deadline from arrival: queueing and dispatch share it (REVIEW-1422 M2)
	switch req.Method {
	case "ping":
		result = map[string]any{"session": s.session}
		if req.V >= 2 { // the request-ID log's identities, from the device (no work slot: no device I/O)
			var ids map[string]any
			if ids, err = s.dispatch("ping", nil, deadline, s.cancelled); err == nil {
				result["v"], result["epoch"], result["generation"], result["plan"] = ctrlVersion, ids["epoch"], ids["generation"], ctrlPlanMethod
			}
		}
	case "seen", "tombstone": // the request-ID log: no device I/O, never queued behind taps
		result, err = s.dispatch(req.Method, req.Params, deadline, s.cancelled)
	case "present_wait":
		after, _ := isUint(req.Params["after"])
		ms, _ := isInt(req.Params["timeout_ms"], 1, 1000)
		result = map[string]any{"count": s.presentWait(after, time.Duration(ms)*time.Millisecond)}
	default:
		wait := time.NewTimer(min(ctrlWorkWait, time.Until(deadline)))
		select {
		case s.work <- struct{}{}:
			wait.Stop()
		case <-wait.C:
			out.Error = cfail("busy", "the device is serving other control calls; nothing was sent", nil)
			return out
		case <-s.cancel:
			wait.Stop()
			out.Error = cfail("no-session", "the device control server is stopping; nothing was sent", nil)
			return out
		}
		result, err = func() (map[string]any, error) {
			defer func() { <-s.work }() // released on a dispatcher panic too (REVIEW-1422 M4)
			return s.dispatch(req.Method, req.Params, deadline, s.cancelled)
		}()
	}
	if a, ok := result["fd"].(attachedFD); ok { // a descriptor for the reply (frame.capture), not a result field
		delete(result, "fd")
		out.fd = a.fd
	}
	var ce *ctrlError
	switch {
	case errors.As(err, &ce):
		out.Error = ce
	case err != nil:
		out.Error = cfail("internal", "device dispatcher failed", nil)
	default:
		out.Result = result
	}
	return out
}

// presentWait returns the activity count as soon as it differs from after, or nil at the timeout or shutdown. DisplayHost
// writes display.tick after every bump of the count, so with that file present the wait blocks on its inotify watch and
// reads the count once per wake (and at most every tickSafety without one: a wake is a hint, the seqlocked page is the
// answer). Without the file (an older DisplayHost, a directory switching generations) it samples every 10 ms as before.
func (s *ctrlServer) presentWait(after uint64, timeout time.Duration) any {
	end := time.Now().Add(timeout)
	var w *tickWatch
	if s.tick != nil {
		w = s.tick() // armed before the first sample: a bump after it is a queued event
		defer w.close()
	}
	for {
		if s.cancelled() {
			return nil
		}
		if s.sample != nil {
			if n, ok := s.sample(); ok && n != after && n >= 1 {
				return n
			}
		}
		left := time.Until(end)
		if left <= 0 {
			return nil
		}
		if w != nil {
			w.wait(s.cancel, min(left, tickSafety))
		} else {
			time.Sleep(min(left, 10*time.Millisecond))
		}
	}
}

// close stops accepting, cancels calls in flight (they see cancelled() at their next lock wait or mailbox step), waits for
// them up to ctrlDrainTimeout, then removes the endpoint.
func (s *ctrlServer) close() {
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	s.closed = true
	close(s.cancel)
	for c := range s.conns {
		_ = c.(*net.UnixConn).CloseRead() //nolint:forcetypeassert // every conn comes from the server's UnixListener
	}
	s.mu.Unlock()
	_ = s.ln.Close()
	done := make(chan struct{})
	go func() { s.wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(ctrlDrainTimeout):
		// past the drain: close every connection both ways, so a worker blocked writing to a slow reader ends now
		// (REVIEW-1422 M5), and give the workers a moment to return
		s.mu.Lock()
		for c := range s.conns {
			_ = c.Close()
		}
		s.mu.Unlock()
		select {
		case <-done:
		case <-time.After(time.Second):
		}
	}
	s.unlink()
	_ = syscall.Close(s.dirFd)
}

// lstatAt stats name in dirfd without following a link (an O_PATH open, which never blocks and opens a socket inode too).
func lstatAt(dirfd int, name string, st *syscall.Stat_t) error {
	fd, err := syscall.Openat(dirfd, name, oPath|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(fd) }()
	return syscall.Fstat(fd, st)
}

// ctrlServeMain serves one control record until stdin reaches EOF: the Python CLI's tests drive the Go server through it.
// The record's path is the first line on stdin (the key holds this process's PID, known to the caller only once it
// started). It prints "ready" once the endpoint is published.
func ctrlServeMain(args []string) int {
	if len(args) != 0 {
		return usage()
	}
	in := bufio.NewReader(os.Stdin)
	line, err := in.ReadString('\n')
	if err != nil {
		logf("ctrl-serve: no record path on stdin")
		return 2
	}
	b, err := os.ReadFile(strings.TrimSpace(line))
	if err != nil {
		logf("ctrl-serve: %v", err)
		return 2
	}
	var rec map[string]any
	if err := json.Unmarshal(b, &rec); err != nil {
		logf("ctrl-serve: %v", err)
		return 2
	}
	dev, err := newCtrlDevice(rec)
	if err != nil {
		logf("ctrl-serve: %v", err)
		return 3
	}
	srv, err := startCtrlServer(dev.socketRoot, rStr(rec, "key"), rStr(rec, "key"), dev.dispatch, dev.sample, dev.tickWatch)
	if err != nil {
		dev.close()
		logf("ctrl-serve: %v", err)
		return 3
	}
	fmt.Println("ready")
	_, _ = io.Copy(io.Discard, in)
	srv.close()
	dev.close()
	return 0
}
