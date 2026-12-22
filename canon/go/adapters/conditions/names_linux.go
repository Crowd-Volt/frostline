package conditions

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest"
	"frostline/internal/sampler"
)

// A device looks names up at its own DNS daemon, on the Unix socket PREFIX/var/run/mDNSResponder. A forward with a name already sits
// on that socket (stack/tools/frostline_fwdnames.py, whose names, lock and repair this file shares); conditions sit there the same
// way: every host name is answered with the device's own forward address, where the relay listens. Only this device's folder is
// touched. The daemon keeps living behind it and answers everything else.

const (
	daemonName = "mDNSResponder"
	daemonKept = "mDNSResponder.fwd-real"
	daemonOurs = "mDNSResponder.fwd-hook"

	opConnection, opQuery, opAddrInfo, opCancel = 1, 8, 15, 63
	replyQuery, replyAddrInfo                   = 68, 72
	flagMore, flagAdd                           = 1, 2
	noSuchRecord                                = -65554
	typeA, typeAAAA                             = 1, 28

	headSize    = 28
	messageMax  = 128 << 10 // a record holds at most 64 KB
	answerTTL   = 2         // seconds: how soon the app asks again once the conditions end
	namesMax    = 256       // connections
	lookupsMax  = 1024      // lookups on their way, of all connections; and the ones an app has not cancelled, of one
	fdsMax      = 8         // descriptors not yet taken, of one connection: a request brings one or two
	requestWait = 5 * time.Second
)

var errNamesHeld = errors.New("a forward with a name holds this device's lookups")

func alive(folder *os.File, dev uint64, name string) bool {
	c, err := guest.DialSocket(folder, dev, name)
	if err != nil {
		return false
	}
	_ = c.Close()
	return true
}

// answerer says at once whether a lookup is the daemon's (pass), else gives the wait for its address ("": no such record), which may take
// its time and ends with its context. address says that it asks where the name leads, not for another record of it.
type answerer func(name string, address bool) (addr func(context.Context) string, pass bool)

// Names answers a device's lookups.
type Names struct {
	answer   answerer
	stop     context.CancelFunc // ends the wait of the lookups on their way
	folder   *os.File
	lock     *os.File
	listener *net.UnixListener
	open     map[*lookups]struct{}
	waiting  chan struct{}  // one for each lookup on its way
	busy     sync.WaitGroup // the open connections and what they started: the folder's descriptor outlives them
	dev      uint64
	ours     uint64
	mu       sync.Mutex
	closed   bool
}

// lockNames takes the lock a named forward's hook holds too (names.lock in the device's forward folder).
func lockNames(path string) (*os.File, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return nil, fmt.Errorf("the forward folder: %w", err)
	}
	lock, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|unix.O_NOFOLLOW, 0o600) // #nosec G304 -- the account's own state folder
	if err != nil {
		return nil, fmt.Errorf("the names lock: %w", err)
	}
	if err := unix.Flock(int(lock.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil { //nolint:gosec // a descriptor
		_ = lock.Close()
		return nil, errNamesHeld
	}
	return lock, nil
}

// HoldNames puts this process on the device's DNS socket.
func HoldNames(ctx context.Context, prefix string, lockPath string, answer answerer) (*Names, error) {
	folder, dev, err := guest.SocketFolder(prefix)
	if err != nil {
		return nil, err //nolint:wrapcheck // the door's own words
	}
	ctx, stop := context.WithCancel(ctx)
	n := &Names{folder: folder, dev: dev, answer: answer, stop: stop, open: map[*lookups]struct{}{}, waiting: make(chan struct{}, lookupsMax)}
	if n.lock, err = lockNames(lockPath); err == nil {
		err = n.install()
	}
	if err != nil {
		n.release()
		return nil, err
	}
	go n.accept(ctx)
	return n, nil
}

func (n *Names) install() error {
	dir := int(n.folder.Fd())
	kept := guest.SocketAt(n.folder, n.dev, daemonKept)
	if kept != 0 && !alive(n.folder, n.dev, daemonKept) {
		_ = unix.Unlinkat(dir, daemonKept, 0) // left by a hook that died, and the daemon behind it is gone too
		kept = 0
	}
	if kept == 0 && !alive(n.folder, n.dev, daemonName) {
		return guest.ErrNoDaemon
	}
	_ = unix.Unlinkat(dir, daemonOurs, 0)
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: guest.SocketPath(n.folder, daemonOurs), Net: "unix"})
	if err != nil {
		return fmt.Errorf("listen in the device's DNS folder: %w", err)
	}
	l.SetUnlinkOnClose(false)
	n.listener = l
	ours := guest.SocketAt(n.folder, n.dev, daemonOurs)
	if ours == 0 {
		return guest.ErrSocketFolder
	}
	if kept == 0 {
		if err := unix.Linkat(dir, daemonName, dir, daemonKept, 0); err != nil {
			return fmt.Errorf("keep the DNS daemon's socket: %w", err)
		}
	}
	if err := unix.Renameat(dir, daemonOurs, dir, daemonName); err != nil { // atomic: a lookup finds one or the other
		return fmt.Errorf("take the DNS daemon's place: %w", err)
	}
	n.ours = ours
	return nil
}

// Installed says the device's lookups still come here: its daemon may have made a new socket.
func (n *Names) Installed() bool { return guest.SocketAt(n.folder, n.dev, daemonName) == n.ours }

// Close gives the device its daemon back, in one rename.
func (n *Names) Close() {
	if n.ours != 0 && n.Installed() {
		dir := int(n.folder.Fd())
		_ = unix.Renameat(dir, daemonKept, dir, daemonName)
	}
	n.release()
}

func (n *Names) release() {
	n.stop()
	if n.listener != nil {
		_ = n.listener.Close()
	}
	n.mu.Lock()
	n.closed = true
	for s := range n.open {
		s.close()
	}
	n.mu.Unlock()
	if n.lock != nil {
		_ = n.lock.Close()
	}
	go func() { // off does not wait for it: a descriptor of the app's may take hours to close (SO_LINGER)
		n.busy.Wait()
		_ = n.folder.Close()
	}()
}

// RepairNames gives a device its daemon back after a holder that died: its dead socket would leave the device without names. It does
// nothing while a live holder has the lock. (frostline_fwdnames.repair, which any forward or status of the device also runs.)
func RepairNames(prefix string, lockPath string) error {
	folder, dev, err := guest.SocketFolder(prefix)
	if err != nil {
		return err //nolint:wrapcheck // the door's own words
	}
	defer func() { _ = folder.Close() }()
	if guest.SocketAt(folder, dev, daemonKept) == 0 {
		return nil
	}
	lock, err := lockNames(lockPath)
	if err != nil {
		return err
	}
	defer func() { _ = lock.Close() }()
	dir := int(folder.Fd())
	if !alive(folder, dev, daemonName) && alive(folder, dev, daemonKept) {
		if err := unix.Renameat(dir, daemonKept, dir, daemonName); err != nil {
			return fmt.Errorf("give the DNS daemon its socket back: %w", err)
		}
		return nil
	}
	_ = unix.Unlinkat(dir, daemonKept, 0) // the daemon made a new socket since, or the kept one is dead too
	return nil
}

func (n *Names) accept(ctx context.Context) {
	full := sampler.Doubling(sampler.Descriptors, 50*time.Millisecond, time.Second)
	for {
		c, err := n.listener.AcceptUnix()
		if err != nil {
			if errors.Is(err, net.ErrClosed) || full.Wait(ctx) != nil {
				return
			}
			continue
		}
		s := &lookups{names: n, client: c, mine: map[[8]byte]bool{}}
		n.mu.Lock()
		if n.closed || len(n.open) >= namesMax {
			n.mu.Unlock()
			_ = c.Close()
			continue
		}
		n.open[s] = struct{}{}
		n.busy.Add(1)
		n.mu.Unlock()
		go func() {
			defer n.busy.Done()
			s.serve(ctx)
			n.mu.Lock()
			delete(n.open, s)
			n.mu.Unlock()
		}()
	}
}

// lookups is one client connection to the DNS socket: each request is answered here or passed on whole, with its descriptors.
type lookups struct {
	names  *Names
	client *net.UnixConn
	daemon *net.UnixConn
	mine   map[[8]byte]bool // requests answered here, by the client's context
	write  sync.Mutex
	shared bool
}

type head struct {
	version, size, flags, op uint32
	context                  [8]byte
	index                    uint32
}

func (h *head) bytes() []byte {
	out := make([]byte, 0, headSize)
	for _, v := range []uint32{h.version, h.size, h.flags, h.op} {
		out = binary.BigEndian.AppendUint32(out, v)
	}
	return binary.BigEndian.AppendUint32(append(out, h.context[:]...), h.index)
}

func parseHead(b []byte) head {
	word := func(i int) uint32 { return binary.BigEndian.Uint32(b[i:]) }
	return head{version: word(0), size: word(4), flags: word(8), op: word(12), context: [8]byte(b[16:24]), index: word(24)}
}

// framed reads exact sizes from a Unix socket and keeps the descriptors that came along, each with where in the stream it arrived:
// requests may come close together, and each descriptor belongs to the one whose last byte carried it.
type framed struct {
	conn *net.UnixConn
	buf  []byte
	fds  []carried
	pos  int // stream offset of buf[0]
}

type carried struct{ end, fd int }

// fill reads once more; false at the end of the stream.
func (f *framed) fill() bool {
	data, oob := make([]byte, 64<<10), make([]byte, unix.CmsgSpace(8*4))
	n, oobn, _, _, err := f.conn.ReadMsgUnix(data, oob)
	end := f.pos + len(f.buf) + max(n, 0)
	if messages, perr := syscall.ParseSocketControlMessage(oob[:max(oobn, 0)]); perr == nil {
		for i := range messages {
			if fds, rerr := syscall.ParseUnixRights(&messages[i]); rerr == nil {
				for _, fd := range fds {
					syscall.CloseOnExec(fd)
					f.fds = append(f.fds, carried{end, fd})
				}
			}
		}
	}
	if err != nil || n == 0 || len(f.fds) > fdsMax { // an app could have them all, and the keeper could not open its next request
		return false
	}
	f.buf = append(f.buf, data[:n]...)
	return true
}

func (f *framed) read(size int) ([]byte, error) {
	for len(f.buf) < size {
		if !f.fill() {
			return nil, io.EOF
		}
	}
	out := f.buf[:size:size]
	f.buf = f.buf[size:]
	f.pos += size
	return out, nil
}

// taken are the descriptors of what was read so far.
func (f *framed) taken() []int {
	var out []int
	f.fds = slices.DeleteFunc(f.fds, func(c carried) bool {
		if c.end <= f.pos {
			out = append(out, c.fd)
			return true
		}
		return false
	})
	return out
}

func (f *framed) drop() {
	for _, c := range f.fds {
		_ = unix.Close(c.fd)
	}
	f.fds = nil
}

func closeFDs(fds []int) {
	for _, fd := range fds {
		_ = unix.Close(fd)
	}
}

// pass sends a whole message on, its descriptors on the last byte as the client library sends them.
func pass(to *net.UnixConn, data []byte, fds []int) error {
	if len(fds) == 0 || len(data) == 0 {
		_, err := to.Write(data)
		return err //nolint:wrapcheck // the pipe's own
	}
	if _, err := to.Write(data[:len(data)-1]); err != nil {
		return err //nolint:wrapcheck // the pipe's own
	}
	_, _, err := to.WriteMsgUnix(data[len(data)-1:], unix.UnixRights(fds...), nil)
	return err //nolint:wrapcheck // the pipe's own
}

func (s *lookups) close() {
	_ = s.client.Close()
	s.write.Lock()
	defer s.write.Unlock()
	if s.daemon != nil {
		_ = s.daemon.Close()
	}
}

func (s *lookups) say(data []byte) error {
	s.write.Lock()
	defer s.write.Unlock()
	_, err := s.client.Write(data)
	return err //nolint:wrapcheck // the pipe's own
}

// behind is the daemon's end of this connection, with its answers copied back whole.
func (s *lookups) behind() (*net.UnixConn, error) {
	if s.daemon != nil {
		return s.daemon, nil
	}
	d, err := guest.DialSocket(s.names.folder, s.names.dev, daemonKept)
	if err != nil {
		return nil, err //nolint:wrapcheck // the door's own words
	}
	s.write.Lock()
	s.daemon = d
	s.write.Unlock()
	s.names.busy.Add(1)
	go func() {
		defer s.names.busy.Done()
		defer func() { _ = s.client.Close() }()
		in := &framed{conn: d}
		defer in.drop()
		for {
			word, err := in.read(4)
			if err != nil {
				return
			}
			message := slices.Clone(word)
			if binary.BigEndian.Uint32(word) == 1 { // a header (an error word is 0 or negative)
				rest, err := in.read(headSize - 4)
				if err != nil {
					return
				}
				message = append(message, rest...)
				size := parseHead(message).size
				if size > messageMax {
					return
				}
				body, err := in.read(int(size))
				if err != nil {
					return
				}
				message = append(message, body...)
			}
			if s.say(message) != nil {
				return
			}
		}
	}()
	return d, nil
}

func (s *lookups) serve(ctx context.Context) {
	defer s.close()
	in := &framed{conn: s.client}
	defer in.drop()
	for len(s.mine) <= lookupsMax {
		_ = s.client.SetReadDeadline(time.Time{}) // an open subscription may idle
		if len(in.buf) == 0 && !in.fill() {
			return
		}
		_ = s.client.SetReadDeadline(time.Now().Add(requestWait)) // a request that started comes whole
		first, err := in.read(headSize)
		if err != nil {
			return
		}
		h := parseHead(first)
		if h.version != 1 || h.size > messageMax { // not a request this file knows: the daemon speaks to the client alone
			s.raw(in, first)
			return
		}
		body, err := in.read(int(h.size))
		if err != nil {
			return
		}
		if fds := in.taken(); !s.request(ctx, &h, append(slices.Clone(first), body...), body, fds) {
			return
		}
	}
}

// raw is a plain pipe to the daemon: the hook can fail to answer a name, it must never break the device's DNS.
func (s *lookups) raw(in *framed, first []byte) {
	d, err := s.behind()
	if err != nil {
		return
	}
	_ = s.client.SetReadDeadline(time.Time{})
	in.buf = append(slices.Clone(first), in.buf...)
	for {
		data := in.buf
		in.pos, in.buf = in.pos+len(data), nil
		fds := in.taken()
		err := pass(d, data, fds)
		closeFDs(fds)
		if err != nil || !in.fill() {
			return
		}
	}
}

// request deals with one whole request; false ends the connection.
func (s *lookups) request(ctx context.Context, h *head, message, body []byte, fds []int) bool {
	if h.op == opQuery || h.op == opAddrInfo {
		if name, kind, ok := s.name(h, body); ok {
			s.write.Lock()
			s.mine[h.context] = true
			s.write.Unlock()
			select { // with too many on their way the app waits to ask for one more
			case s.names.waiting <- struct{}{}:
			case <-ctx.Done():
				closeFDs(fds)
				return false
			}
			answered := make(chan bool, 1)
			s.names.busy.Add(1)
			go func() {
				defer func() { <-s.names.waiting; s.names.busy.Done() }()
				reply, toDaemon := s.names.answer(strings.ToLower(strings.TrimSuffix(name, ".")), h.op == opAddrInfo || leads(kind))
				if toDaemon {
					answered <- false
					return
				}
				answered <- true
				s.answer(h, name, kind, reply(ctx), fds)
			}()
			if <-answered {
				return true
			}
			s.write.Lock()
			delete(s.mine, h.context)
			s.write.Unlock()
		}
	}
	defer closeFDs(fds)
	s.write.Lock()
	cancelled := h.op == opCancel && s.mine[h.context]
	delete(s.mine, h.context)
	s.write.Unlock()
	if cancelled {
		return true
	}
	if h.op == opConnection {
		s.shared = true
	}
	d, err := s.behind()
	return err == nil && pass(d, message, fds) == nil
}

// leads says that a record of this type is part of where a name leads: A, AAAA, SVCB and HTTPS. Any other (SRV, TXT, MX) says something
// else of the name, and only the daemon knows it.
func leads(rrtype uint16) bool {
	return rrtype == typeA || rrtype == typeAAAA || rrtype == 64 || rrtype == 65
}

// answer writes a lookup's answer. On a shared connection the error word goes to the request's own descriptor, and a request that was
// cancelled meanwhile gets nothing more.
func (s *lookups) answer(h *head, name string, kind uint16, addr string, fds []int) {
	defer closeFDs(fds)
	var out []byte
	if h.op == opQuery {
		if kind != typeA {
			addr = ""
		}
		out = record(replyQuery, h.context, name, kind, addr, false)
	} else {
		if kind == 0 {
			kind = 3 // no protocol asked for: both
		}
		if kind&1 != 0 {
			out = append(out, record(replyAddrInfo, h.context, name, typeA, addr, kind&2 != 0)...)
		}
		if kind&2 != 0 {
			out = append(out, record(replyAddrInfo, h.context, name, typeAAAA, "", false)...)
		}
	}
	good := make([]byte, 4)
	s.write.Lock()
	wanted := s.mine[h.context]
	s.write.Unlock()
	if s.shared {
		for _, fd := range fds[:min(len(fds), 1)] {
			_ = unix.SetNonblock(fd, true) // it is the app's, and may be full
			_, _ = unix.Write(fd, good)
		}
		if !wanted {
			return
		}
	} else {
		out = append(good, out...)
	}
	_ = s.say(out)
}

// name is the host name a lookup request asks for.
func (s *lookups) name(h *head, body []byte) (name string, rrtype uint16, ok bool) {
	if s.shared { // a path first
		_, after, found := strings.Cut(string(body), "\x00")
		if !found {
			return "", 0, false
		}
		body = []byte(after)
	}
	skip := 8 // flags and interface
	if h.op == opAddrInfo {
		skip = 12 // and the protocol
	}
	if len(body) < skip {
		return "", 0, false
	}
	text, after, found := strings.Cut(string(body[skip:]), "\x00")
	if !found {
		return "", 0, false
	}
	text = strings.Clone(text) // the relay remembers it, and not what the app sent behind it
	if h.op == opAddrInfo {
		return text, uint16(binary.BigEndian.Uint32(body[8:]) & 3), true //nolint:gosec // two bits
	}
	if len(after) < 4 {
		return "", 0, false
	}
	return text, binary.BigEndian.Uint16([]byte(after)), binary.BigEndian.Uint16([]byte(after[2:])) == 1
}

func record(op uint32, context [8]byte, name string, rrtype uint16, addr string, more bool) []byte {
	flags, code, ttl := uint32(flagAdd), int32(noSuchRecord), uint32(0)
	var data []byte
	if ip, err := netip.ParseAddr(addr); err == nil && ip.Is4() {
		four := ip.As4()
		data, code, ttl = four[:], 0, answerTTL
	}
	if more {
		flags |= flagMore
	}
	body := binary.BigEndian.AppendUint32(nil, flags)
	body = binary.BigEndian.AppendUint32(body, 0)
	body = binary.BigEndian.AppendUint32(body, uint32(code)) //nolint:gosec // the wire's two's complement
	body = append(append(body, strings.TrimSuffix(name, ".")...), '.', 0)
	for _, v := range []uint16{rrtype, 1, uint16(len(data))} { //nolint:gosec // 0 or 4
		body = binary.BigEndian.AppendUint16(body, v)
	}
	body = binary.BigEndian.AppendUint32(append(body, data...), ttl)
	h := head{version: 1, size: uint32(len(body)), op: op, context: context} //nolint:gosec // a short name
	return append(h.bytes(), body...)
}
