package conditions

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest"
)

// prefixWithDaemon is a device folder with a stand-in DNS daemon that answers every request with its own mark.
func prefixWithDaemon(t *testing.T) (prefix, lock string) {
	t.Helper()
	prefix = t.TempDir()
	if err := os.MkdirAll(filepath.Join(prefix, "private", "var", "run"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("private/var", filepath.Join(prefix, "var")); err != nil {
		t.Fatal(err)
	}
	t.Chdir(filepath.Join(prefix, "private", "var", "run")) // a socket's path is short
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: daemonName, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	l.SetUnlinkOnClose(false)
	t.Cleanup(func() { _ = l.Close() })
	go func() {
		for {
			c, err := l.AcceptUnix()
			if err != nil {
				return
			}
			go func() {
				in := &framed{conn: c}
				for {
					first, err := in.read(headSize)
					if err != nil {
						return
					}
					h := parseHead(first)
					if _, err = in.read(int(h.size)); err != nil {
						return
					}
					for _, fd := range in.taken() {
						_, _ = unix.Write(fd, []byte("DMN!"))
						_ = unix.Close(fd)
					}
					_, _ = c.Write(record(replyAddrInfo, h.context, "daemon", typeA, "9.9.9.9", false))
				}
			}()
		}
	}()
	return prefix, filepath.Join(t.TempDir(), "names.lock")
}

func ask(op uint32, context byte, shared bool, name string, kind uint32) []byte {
	var body []byte
	if shared {
		body = append(body, 0)
	}
	body = append(body, make([]byte, 8)...)
	if op == opAddrInfo {
		body = binary.BigEndian.AppendUint32(body, kind)
	}
	body = append(append(body, name...), 0)
	if op == opQuery {
		body = append(body, 0, byte(kind), 0, 1)
	}
	h := head{version: 1, size: uint32(len(body)), op: op, context: [8]byte{context}} //nolint:gosec // a short name
	return append(h.bytes(), body...)
}

func dialDevice(t *testing.T, prefix string) *net.UnixConn {
	t.Helper()
	folder, dev, err := guest.SocketFolder(prefix)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = folder.Close() }()
	c, err := guest.DialSocket(folder, dev, daemonName)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	_ = c.SetDeadline(time.Now().Add(5 * time.Second))
	return c
}

func readRecord(t *testing.T, in *framed) (context byte, rrtype uint16, code int32, addr string) {
	t.Helper()
	first, err := in.read(headSize)
	if err != nil {
		t.Fatal("no answer:", err)
	}
	h := parseHead(first)
	body, err := in.read(int(h.size))
	if err != nil {
		t.Fatal(err)
	}
	end := 12 + bytes.IndexByte(body[12:], 0) + 1
	size := binary.BigEndian.Uint16(body[end+4:])
	if size == 4 {
		addr = net.IP(body[end+6 : end+10]).String()
	}
	return h.context[0], binary.BigEndian.Uint16(body[end:]), int32(binary.BigEndian.Uint32(body[8:])), addr //nolint:gosec // the wire's two's complement
}

func held(t *testing.T, prefix, lock string) *Names {
	t.Helper()
	n, err := HoldNames(t.Context(), prefix, lock, func(name string, _ bool) (func(context.Context) string, bool) {
		if name == "local.example.test" {
			return nil, true
		}
		return func(context.Context) string {
			if name == "slow.example.test" {
				time.Sleep(150 * time.Millisecond)
			}
			return "127.100.1.2"
		}, false
	})
	if err != nil {
		t.Fatal(err)
	}
	return n
}

func TestEveryNameIsAnsweredAndTheRestReachesTheDaemon(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	n := held(t, prefix, lock)
	defer n.Close()

	own := dialDevice(t, prefix) // a request on a connection of its own: an error word, then the answers
	_, _ = own.Write(ask(opAddrInfo, 1, false, "API.example.test.", 3))
	in := &framed{conn: own}
	if word, err := in.read(4); err != nil || !bytes.Equal(word, make([]byte, 4)) {
		t.Fatalf("%v %v", word, err)
	}
	if _, kind, code, addr := readRecord(t, in); kind != typeA || code != 0 || addr != "127.100.1.2" {
		t.Errorf("A: %d %d %s", kind, code, addr)
	}
	if _, kind, code, _ := readRecord(t, in); kind != typeAAAA || code != noSuchRecord {
		t.Errorf("AAAA: %d %d", kind, code)
	}

	https := dialDevice(t, prefix) // type 65 would move the app to QUIC or hide the host's name
	_, _ = https.Write(ask(opQuery, 1, false, "api.example.test", 65))
	in = &framed{conn: https}
	_, _ = in.read(4)
	if _, kind, code, _ := readRecord(t, in); kind != 65 || code != noSuchRecord {
		t.Errorf("HTTPS record: %d %d", kind, code)
	}

	other := dialDevice(t, prefix)
	_, _ = other.Write(ask(opAddrInfo, 7, false, "local.example.test", 1))
	if context, _, _, addr := readRecord(t, &framed{conn: other}); context != 7 || addr != "9.9.9.9" {
		t.Errorf("the daemon's answer: %d %s", context, addr)
	}
}

func TestRequestsOnASharedConnectionKeepTheirOwnDescriptors(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	n := held(t, prefix, lock)
	defer n.Close()
	c := dialDevice(t, prefix)
	in := &framed{conn: c}
	open := head{version: 1, op: opConnection}
	_, _ = c.Write(open.bytes())
	if _, _, _, addr := readRecord(t, in); addr != "9.9.9.9" { // the stand-in answers everything
		t.Fatal(addr)
	}
	pipe := func(message []byte) *os.File {
		r, w, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = r.Close() })
		if err := pass(c, message, []int{int(w.Fd())}); err != nil {
			t.Fatal(err)
		}
		_ = w.Close()
		_ = r.SetReadDeadline(time.Now().Add(3 * time.Second))
		return r
	}
	slow := pipe(ask(opAddrInfo, 1, true, "slow.example.test", 1))
	daemon := pipe(ask(opAddrInfo, 2, true, "local.example.test", 1))
	cancelled := pipe(ask(opAddrInfo, 3, true, "slow.example.test", 1))
	h := head{version: 1, op: opCancel, context: [8]byte{3}}
	_, _ = c.Write(h.bytes())
	word := func(f *os.File) string {
		b := make([]byte, 4)
		_, _ = f.Read(b)
		return string(b)
	}
	if got := word(daemon); got != "DMN!" {
		t.Errorf("the daemon's request got %q", got)
	}
	if got := word(slow); got != "\x00\x00\x00\x00" {
		t.Errorf("the answered request got %q", got)
	}
	_ = word(cancelled)
	seen := map[byte]string{}
	for range 2 {
		context, _, _, addr := readRecord(t, in)
		seen[context] = addr
	}
	if seen[1] != "127.100.1.2" || seen[2] != "9.9.9.9" {
		t.Errorf("%v", seen)
	}
	_ = c.SetReadDeadline(time.Now().Add(300 * time.Millisecond))
	if _, err := in.read(1); err == nil {
		t.Error("a cancelled lookup was answered")
	}
}

func TestTheDeviceGetsItsDaemonBack(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	daemonAnswers := func() bool {
		c := dialDevice(t, prefix)
		_, _ = c.Write(ask(opAddrInfo, 1, false, "api.example.test", 1))
		_, _, _, addr := readRecord(t, &framed{conn: c})
		return addr == "9.9.9.9"
	}
	n := held(t, prefix, lock)
	if _, err := HoldNames(t.Context(), prefix, lock, nil); !errors.Is(err, errNamesHeld) {
		t.Errorf("a second holder: %v", err)
	}
	if err := RepairNames(prefix, lock); !errors.Is(err, errNamesHeld) { // a live holder keeps it
		t.Errorf("repair beside a live holder: %v", err)
	}
	n.Close()
	if !daemonAnswers() {
		t.Error("after Close the daemon does not answer")
	}
	n = held(t, prefix, lock) // a holder that is killed: its socket is dead and its lock is gone, nothing was given back
	n.release()
	if err := RepairNames(prefix, lock); err != nil {
		t.Fatal(err)
	}
	if !daemonAnswers() {
		t.Error("after a killed holder the daemon does not answer")
	}
	if err := RepairNames(prefix, lock); err != nil {
		t.Errorf("a second repair: %v", err)
	}
}

func TestAFolderTheDeviceSwappedIsRefused(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	elsewhere := t.TempDir()
	if err := os.Rename(filepath.Join(prefix, "private", "var", "run"), filepath.Join(prefix, "gone")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, filepath.Join(prefix, "private", "var", "run")); err != nil {
		t.Fatal(err)
	}
	if _, err := HoldNames(t.Context(), prefix, lock, nil); !errors.Is(err, guest.ErrSocketFolder) {
		t.Errorf("a link out of the device was followed: %v", err)
	}
}

// closes has the names end: what an app does must not hold that up.
func closes(t *testing.T, n *Names) {
	t.Helper()
	closed := make(chan struct{})
	go func() { n.Close(); close(closed) }()
	select {
	case <-closed:
	case <-time.After(20 * time.Second):
		t.Fatal("it does not end")
	}
}

// waitingNames holds lookups back until the names end, and counts them.
func waitingNames(t *testing.T) (n *Names, prefix string, begun, ended *atomic.Int64) {
	t.Helper()
	prefix, lock := prefixWithDaemon(t)
	begun, ended = new(atomic.Int64), new(atomic.Int64)
	n, err := HoldNames(t.Context(), prefix, lock, func(string, bool) (func(context.Context) string, bool) {
		return func(ctx context.Context) string { begun.Add(1); <-ctx.Done(); ended.Add(1); return "" }, false
	})
	if err != nil {
		t.Fatal(err)
	}
	return n, prefix, begun, ended
}

func reaches(t *testing.T, count *atomic.Int64, want int64) {
	t.Helper()
	for began := time.Now(); count.Load() < want; time.Sleep(time.Millisecond) {
		if time.Since(began) > 20*time.Second {
			t.Fatalf("%d of %d", count.Load(), want)
		}
	}
}

// The device's DNS daemon started again, or the conditions end: what holds a lookup back must not hold up the rest.
func TestClosingEndsTheWaitOfTheLookupsOnTheirWay(t *testing.T) {
	n, prefix, begun, ended := waitingNames(t)
	_, _ = dialDevice(t, prefix).Write(ask(opAddrInfo, 1, false, "api.example.test", 1))
	reaches(t, begun, 1)
	closes(t, n)
	reaches(t, ended, 1)
}

// fill writes until to takes no more.
func fill(to interface {
	io.Writer
	SetWriteDeadline(t time.Time) error
},
) {
	_ = to.SetWriteDeadline(time.Now().Add(200 * time.Millisecond))
	for full := false; !full; {
		_, err := to.Write(make([]byte, 64<<10))
		full = err != nil
	}
}

// sharedAsk asks for a name on a shared connection, with f for the error word.
func sharedAsk(t *testing.T, prefix string, f *os.File) *framed {
	t.Helper()
	c := dialDevice(t, prefix)
	open := head{version: 1, op: opConnection}
	_, _ = c.Write(open.bytes())
	in := &framed{conn: c}
	readRecord(t, in) // the stand-in daemon's
	fd := int(f.Fd())
	if err := errors.Join(unix.SetNonblock(fd, false), pass(c, ask(opAddrInfo, 1, true, "api.example.test", 1), []int{fd})); err != nil {
		t.Fatal(err)
	}
	return in
}

func TestAnAppsFullPipeDoesNotHoldItsAnswer(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	n := held(t, prefix, lock)
	defer n.Close()
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _, _ = r.Close(), w.Close() }()
	fill(w)
	if _, _, _, addr := readRecord(t, sharedAsk(t, prefix, w)); addr != "127.100.1.2" {
		t.Errorf("%q", addr)
	}
}

// The last copy of a socket that lingers takes an hour to close, and an app can leave that one here.
func TestClosingDoesNotWaitForAnAppsDescriptor(t *testing.T) {
	n, prefix, begun, _ := waitingNames(t)
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	fill(c)
	tcp := c.(*net.TCPConn) //nolint:forcetypeassert // a TCP listener's
	f, err := tcp.File()
	if err = errors.Join(err, tcp.SetLinger(3600), tcp.Close()); err != nil {
		t.Fatal(err)
	}
	sharedAsk(t, prefix, f)
	reaches(t, begun, 1)
	_ = f.Close()
	closes(t, n)
}

func TestAHalfSentRequestHoldsAFewDescriptorsAtMost(t *testing.T) {
	t.Chdir(t.TempDir())
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: "s", Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	app, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: "s", Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	c, err := l.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	open := func() int {
		all, _ := os.ReadDir("/proc/self/fd")
		return len(all)
	}
	in, before := &framed{conn: c}, open()
	for range 50 {
		if err := pass(app, []byte("x"), []int{0, 0, 0, 0}); err != nil {
			t.Fatal(err)
		}
	}
	for range 50 {
		if !in.fill() {
			break
		}
	}
	if held := open() - before; held > 3*fdsMax { // what other tests started comes and goes
		t.Errorf("%d descriptors are held", held)
	}
	in.drop()
}

// many is count lookups on one shared connection, none of them cancelled.
func many(count int) []byte {
	open := head{version: 1, op: opConnection}
	out := open.bytes()
	for i := range count {
		one := ask(opAddrInfo, 1, true, "api.example.test", 1)
		binary.BigEndian.PutUint32(one[16:], uint32(i+1)) //nolint:gosec // a small number
		out = append(out, one...)
	}
	return out
}

func TestTheLookupsOnTheirWayAreBounded(t *testing.T) {
	n, prefix, begun, _ := waitingNames(t)
	for range 3 {
		_, _ = dialDevice(t, prefix).Write(many(lookupsMax / 2))
	}
	reaches(t, begun, lookupsMax)
	time.Sleep(100 * time.Millisecond)
	if got := begun.Load(); got != lookupsMax {
		t.Errorf("%d lookups are on their way", got)
	}
	closes(t, n)
}

func TestWhatOneConnectionLeavesBehindIsBounded(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	n := held(t, prefix, lock)
	defer n.Close()
	c := dialDevice(t, prefix)
	_ = c.SetDeadline(time.Now().Add(20 * time.Second))
	_, _ = c.Write(many(lookupsMax + 1))
	if _, err := io.Copy(io.Discard, c); errors.Is(err, os.ErrDeadlineExceeded) {
		t.Error("lookups that are never cancelled are remembered without end")
	}
}

func TestTheConnectionsForLookupsAreBounded(t *testing.T) {
	n, prefix, _, _ := waitingNames(t)
	defer closes(t, n)
	for range namesMax {
		dialDevice(t, prefix)
	}
	if _, err := dialDevice(t, prefix).Read(make([]byte, 1)); errors.Is(err, os.ErrDeadlineExceeded) {
		t.Errorf("more than %d connections are kept", namesMax)
	}
}

// A lookup's name is kept, and what the app sent behind it is not.
func TestANameHoldsNoMoreThanItsText(t *testing.T) {
	prefix, lock := prefixWithDaemon(t)
	const lookups = 100
	kept := make(chan string, lookups)
	n, err := HoldNames(t.Context(), prefix, lock, func(name string, _ bool) (func(context.Context) string, bool) {
		kept <- name
		return func(context.Context) string { return "" }, false
	})
	if err != nil {
		t.Fatal(err)
	}
	defer n.Close()
	padded := func(size int) *framed {
		message := append(ask(opAddrInfo, 1, false, "api.example.test", 1), make([]byte, size)...)
		binary.BigEndian.PutUint32(message[4:], uint32(len(message)-headSize)) //nolint:gosec // a small number
		c := dialDevice(t, prefix)
		_, _ = c.Write(message)
		return &framed{conn: c}
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	for range lookups {
		in := padded(100 << 10)
		_, _ = in.read(4)
		readRecord(t, in)
		_ = in.conn.Close()
	}
	runtime.GC()
	runtime.ReadMemStats(&after)
	if grown := int(after.HeapAlloc) - int(before.HeapAlloc); len(kept) != lookups || grown > 3<<20 { //nolint:gosec // a heap's size
		t.Errorf("%d names hold %d KB", len(kept), grown>>10)
	}
	if _, _, _, addr := readRecord(t, padded(messageMax)); addr != "9.9.9.9" { // no lookup is so long: the daemon's to answer
		t.Errorf("a request over the limit was read whole: %q", addr)
	}
}
