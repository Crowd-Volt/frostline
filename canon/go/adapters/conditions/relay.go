package conditions

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"regexp"
	"slices"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"frostline/domain/conditions"
	"frostline/internal/netprobe"
	"frostline/internal/sampler"
)

const (
	// firstBytesWait is how long a new connection may take to say which host it wants.
	firstBytesWait = 15 * time.Second
	// dialWait bounds reaching the real host.
	dialWait = 20 * time.Second
	// maxOpen bounds the device's connections through the relay; one more is reset.
	maxOpen = 512
	// queued bounds the bytes on their way in one direction of one connection, and queuedPieces how many pieces they are.
	queued       = 256 << 10
	queuedPieces = 512
	// askedMax bounds the names the relay remembers, and refusedMax the refusals an answer names.
	askedMax   = 1024
	refusedMax = 20
	// chunkTime is about how long one read holds a slow link, so connections take turns.
	chunkTime = 20 * time.Millisecond
	chunkMin  = 1460
	chunkMax  = 16 << 10
)

// Counts is what the relay carried since it began.
type Counts struct {
	Connections int64 `json:"connections"`
	Open        int64 `json:"open"`
	BytesDown   int64 `json:"bytes_down"`
	BytesUp     int64 `json:"bytes_up"`
	Packets     int64 `json:"packets"`
	Lost        int64 `json:"lost"`
	Refused     int64 `json:"refused"`
	Lookups     int64 `json:"lookups"`
}

// link is the line in force: a set of conditions from the moment it was set. changed closes when another takes its place.
type link struct {
	line    *conditions.Line
	began   time.Time
	changed chan struct{}
	network conditions.Network
	mu      sync.Mutex
}

func (l *link) now() time.Duration { return time.Since(l.began) }

// send offers size bytes to one way of the line now.
func (l *link) send(up bool, size int) (free, arrives time.Time, pass conditions.Passage) {
	l.mu.Lock()
	defer l.mu.Unlock()
	way := l.line.Down
	if up {
		way = l.line.Up
	}
	pass = way.Send(l.now(), size)
	return l.began.Add(pass.Free), l.began.Add(pass.Arrives), pass
}

// roundTrip is how long one exchange takes now: what a lookup and a TCP handshake cost, an outage included.
func (l *link) roundTrip() time.Duration {
	l.mu.Lock()
	defer l.mu.Unlock()
	now := l.now()
	wait := l.line.RoundTrip()
	if out, gone := l.line.Out(now); gone {
		wait += out.End - now
	}
	return wait
}

// hostText says that a name is written as host names are. The device chooses it, and a person's terminal shows it.
var hostText = regexp.MustCompile(`^[a-z0-9_.-]{1,253}$`)

// Relay carries a device's connections to their hosts as its conditions say.
type Relay struct {
	dial    func(ctx context.Context, host string, port int) (net.Conn, error)
	conns   map[net.Conn]struct{}
	link    atomic.Pointer[link]
	resolve func(ctx context.Context, network, host string) ([]netip.Addr, error)
	machine func() ([]netip.Prefix, error) // what is this machine, for a device with a localhost of its own; nil for any other
	asked   []string                       // the names the device looked up and was led here by, each once, the last one last
	refused []conditions.Refused           // what it could not reach since the last request
	counts  struct{ connections, open, down, up, packets, lost, refused, lookups atomic.Int64 }
	mu      sync.Mutex
}

// NewRelay is a relay with no conditions set: bytes pass as they come.
func NewRelay() *Relay {
	r := &Relay{resolve: net.DefaultResolver.LookupNetIP, conns: map[net.Conn]struct{}{}}
	r.dial = r.dialHost
	r.Set(conditions.Network{}, 0, 1)
	return r
}

// Set puts conditions in force at once, for open connections too. Going offline resets those. scale is how many times slower than the
// box's the device's clocks run.
func (r *Relay) Set(n conditions.Network, seed uint64, scale int) {
	next := &link{line: conditions.NewLine(n, seed, scale), began: time.Now(), changed: make(chan struct{}), network: n}
	if old := r.link.Swap(next); old != nil {
		close(old.changed)
	}
	if n.Offline {
		r.reset()
	}
}

// Wall says whether the device has a localhost of its own (up --own-localhost): machine is then what it reaches nothing of, else nil.
func (r *Relay) Wall(machine func() ([]netip.Prefix, error)) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.machine = machine
}

// reset ends every open connection the way a lost network does.
func (r *Relay) reset() {
	r.mu.Lock()
	defer r.mu.Unlock()
	for c := range r.conns {
		abort(c)
	}
}

func abort(c net.Conn) {
	if tcp, ok := c.(*net.TCPConn); ok {
		_ = tcp.SetLinger(0)
	}
	_ = c.Close()
}

// ask remembers a name the device looked up.
func (r *Relay) ask(name string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.asked = slices.DeleteFunc(r.asked, func(n string) bool { return n == name })
	r.asked = append(r.asked[max(0, len(r.asked)-askedMax+1):], name)
}

// whose is the host a connection goes to: the one its first bytes name, or the only one there is. Only a name the device looked up will
// do. The relay dials from outside the device, so an address, or a name of the app's choosing, could lead it where a device may not go.
func (r *Relay) whose(named string) (host, why string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	switch {
	case slices.Contains(r.asked, named):
		return named, ""
	case named != "":
		return "", "the device did not look this name up"
	case len(r.asked) == 1:
		return r.asked[0], ""
	}
	return "", fmt.Sprintf("the connection does not say which of %d names it is for", len(r.asked))
}

// note remembers a server the device could not reach, for the answer.
func (r *Relay) note(host string, port int, why string) {
	if !hostText.MatchString(host) {
		host = ""
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	for i := range r.refused {
		if f := &r.refused[i]; f.Host == host && f.Port == port {
			f.Times, f.Why = f.Times+1, why
			return
		}
	}
	if len(r.refused) < refusedMax {
		r.refused = append(r.refused, conditions.Refused{Host: host, Port: port, Times: 1, Why: why})
	}
}

// Refused is what the device could not reach since forget.
func (r *Relay) Refused() []conditions.Refused {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]conditions.Refused{}, r.refused...)
}

func (r *Relay) forget() {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.refused = nil
}

// Counts reads the counters.
func (r *Relay) Counts() Counts {
	c := &r.counts
	return Counts{Connections: c.connections.Load(), Open: c.open.Load(), BytesDown: c.down.Load(), BytesUp: c.up.Load(),
		Packets: c.packets.Load(), Lost: c.lost.Load(), Refused: c.refused.Load(), Lookups: c.lookups.Load()}
}

// errBlocked is a host no device may reach through the relay: the cloud's metadata service.
var errBlocked = errors.New("this host is not reachable from a device")

// errMachine is a host that is this machine, for a device that has a localhost of its own.
var errMachine = errors.New("this name leads to this machine, and the app has a localhost of its own")

// dialHost reaches a host by the box's own resolver. The relay runs beside the device, not in it, so it refuses what a guard on the
// device's own sockets would: metadata addresses, by name or by what the name resolves to, and this machine for a device with a localhost
// of its own.
func (r *Relay) dialHost(ctx context.Context, host string, port int) (net.Conn, error) {
	if netprobe.Classify(host) == netprobe.Blocked {
		return nil, errBlocked
	}
	addrs, err := r.resolve(ctx, "ip", host)
	if err != nil {
		return nil, err //nolint:wrapcheck // the resolver names the host itself
	}
	r.mu.Lock()
	machine, here := r.machine, []netip.Prefix(nil)
	r.mu.Unlock()
	if machine != nil {
		if here, err = machine(); err != nil {
			return nil, fmt.Errorf("the addresses of this machine: %w", err)
		}
	}
	err = errBlocked
	for _, a := range addrs {
		if blockedAddr(a) {
			continue
		}
		if a = a.Unmap(); machine != nil && (a.IsLoopback() || slices.ContainsFunc(here, func(p netip.Prefix) bool { return p.Contains(a.WithZone("")) })) {
			err = errMachine
			continue
		}
		var conn net.Conn
		dialer := net.Dialer{Timeout: dialWait / 2}
		if conn, err = dialer.DialContext(ctx, "tcp", net.JoinHostPort(a.String(), strconv.Itoa(port))); err == nil {
			return conn, nil
		}
	}
	return nil, err //nolint:wrapcheck // a dial's error names the address
}

func blockedAddr(a netip.Addr) bool {
	a = a.Unmap()
	return a.IsLinkLocalUnicast() || a.IsUnspecified() || a.IsMulticast() || netprobe.Classify(a.String()) == netprobe.Blocked
}

// Serve takes the device's connections to port on l until l closes. admit says whether a connection is the device's own.
func (r *Relay) Serve(ctx context.Context, l net.Listener, port int, admit func(net.Conn) bool) {
	full := sampler.Doubling(sampler.Descriptors, 50*time.Millisecond, time.Second)
	for {
		c, err := l.Accept()
		if err != nil {
			if errors.Is(err, net.ErrClosed) || full.Wait(ctx) != nil {
				return
			}
			continue
		}
		go func() {
			if !admit(c) || r.link.Load().network.Offline || r.counts.open.Load() >= maxOpen {
				r.counts.refused.Add(1)
				abort(c)
				return
			}
			r.carry(ctx, c, port)
		}()
	}
}

func (r *Relay) track(c net.Conn, on bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if on {
		r.conns[c] = struct{}{}
	} else {
		delete(r.conns, c)
	}
}

// carry takes one connection to the host its first bytes name.
func (r *Relay) carry(ctx context.Context, device net.Conn, port int) {
	r.counts.connections.Add(1)
	r.counts.open.Add(1)
	defer r.counts.open.Add(-1)
	r.track(device, true)
	defer r.track(device, false)
	defer func() { _ = device.Close() }()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	// the kernel already answered the device's connect: the handshake's round trip is charged before the first bytes go on
	handshake := time.Now().Add(r.link.Load().roundTrip())
	_ = device.SetReadDeadline(time.Now().Add(firstBytesWait))
	first, host := make([]byte, 0, 2048), ""
	for {
		buffer := make([]byte, 4096)
		n, err := device.Read(buffer)
		first = append(first, buffer[:n]...)
		var more bool
		if host, more = hostOf(first); !more || err != nil {
			break
		}
	}
	_ = device.SetReadDeadline(time.Time{})
	if len(first) == 0 {
		return
	}
	named := host
	host, why := r.whose(named)
	if why != "" {
		r.counts.refused.Add(1)
		abort(device)
		r.note(named, port, why)
		return
	}
	reach, stop := context.WithTimeout(ctx, dialWait)
	remote, err := r.dial(reach, host, port)
	stop()
	if err != nil {
		r.counts.refused.Add(1)
		abort(device)
		if errors.Is(err, errMachine) {
			r.note(host, port, err.Error())
		}
		return
	}
	r.track(remote, true)
	defer r.track(remote, false)
	defer func() { _ = remote.Close() }()
	r.holdUntil(ctx, handshake)

	var both sync.WaitGroup
	both.Add(2)
	go func() { defer both.Done(); r.pump(ctx, remote, device, first, true) }()
	go func() { defer both.Done(); r.pump(ctx, device, remote, nil, false) }()
	both.Wait()
}

// holdUntil holds bytes back until t, or until other conditions are set: what was held back then goes on at once.
func (r *Relay) holdUntil(ctx context.Context, t time.Time) {
	left := time.Until(t)
	if left <= 0 {
		return
	}
	timer := time.NewTimer(left)
	defer timer.Stop()
	select {
	case <-timer.C:
	case <-ctx.Done():
	case <-r.link.Load().changed:
	}
}

type parcel struct {
	due  time.Time
	data []byte
}

// pump carries one direction. A reader offers each piece to the line and reads on when the line is free; a writer hands each over
// when it is due, in order.
func (r *Relay) pump(ctx context.Context, to, from net.Conn, first []byte, up bool) {
	carried := &r.counts.down
	if up {
		carried = &r.counts.up
	}
	pieces := make(chan parcel, queuedPieces)
	room := make(chan struct{}, 1)
	var waiting atomic.Int64
	go func() {
		defer close(pieces)
		take := func(data []byte) bool {
			for len(data) > 0 {
				l := r.link.Load()
				size := min(len(data), pieceSize(l.network, up))
				free, due, pass := l.send(up, size)
				r.counts.packets.Add(int64(pass.Packets))
				r.counts.lost.Add(int64(pass.Lost))
				waiting.Add(int64(size))
				select {
				case pieces <- parcel{due, data[:size]}:
				case <-ctx.Done():
					return false
				}
				data = data[size:]
				r.holdUntil(ctx, free)
				for waiting.Load() > queued {
					select {
					case <-room:
					case <-ctx.Done():
						return false
					}
				}
			}
			return ctx.Err() == nil
		}
		if !take(first) {
			return
		}
		buffer := make([]byte, chunkMax)
		for {
			n, err := from.Read(buffer[:pieceSize(r.link.Load().network, up)])
			if n > 0 && !take(bytes.Clone(buffer[:n])) { // its own size: a small piece on its way holds no whole buffer
				return
			}
			if err != nil {
				if !errors.Is(err, io.EOF) { // a reset goes on as a reset
					abort(to)
				}
				return
			}
		}
	}()
	for piece := range pieces {
		r.holdUntil(ctx, piece.due)
		n, err := to.Write(piece.data)
		carried.Add(int64(n))
		waiting.Add(-int64(len(piece.data)))
		select {
		case room <- struct{}{}:
		default:
		}
		if err != nil {
			abort(from)
			for left := range pieces { // let the reader end: it may wait for room
				waiting.Add(-int64(len(left.data)))
				select {
				case room <- struct{}{}:
				default:
				}
			}
			return
		}
	}
	if half, ok := to.(interface{ CloseWrite() error }); ok {
		_ = half.CloseWrite()
	}
}

// pieceSize is how much one read takes: about chunkTime of the link.
func pieceSize(n conditions.Network, up bool) int {
	kbps := n.DownKbps
	if up {
		kbps = n.UpKbps
	}
	if kbps == 0 {
		return chunkMax
	}
	return min(chunkMax, max(chunkMin, int(float64(kbps)/8*float64(chunkTime.Milliseconds()))))
}
