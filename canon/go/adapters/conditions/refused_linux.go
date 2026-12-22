package conditions

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"net/netip"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
	"frostline/domain/conditions"
	"frostline/domain/model"
	"frostline/internal/sampler"
)

// A host name leads the device to its own address, where the relay answers at the ports it has leases for and the box's guard refuses
// every other. So the relay takes a lease for a port the app uses: before the first request for a port it is known to use already, and
// else as soon as a connection was refused, for the next try.

const (
	// maxPorts bounds the ports of one device; each takes one of the account's eight forward leases.
	maxPorts = 6
	// refusedMax bounds the refusals an answer names.
	refusedMax = 20
	// nameWait is how long after a refusal the app's log may still name the port.
	nameWait = 2 * time.Second
	// askedOnce is how old the device's last lookup may be for a refused connection to be about its name.
	askedOnce = time.Minute
	// logTail is how much of the end of the app's log is read.
	logTail = 256 << 10
	// consoleLog is where the runtime writes a React Native app's requests: each origin that answered, each request that failed.
	consoleLog = "frostline-js-console.log"
	// cannotConnect is NSURLErrorCannotConnectToHost.
	cannotConnect = -1004

	tcpDestroyed   = 1 // SKNLGRP_INET_TCP_DESTROY
	diagInfo       = 2 // INET_DIAG_INFO, a struct tcp_info
	infoBytesAcked = 120
	diagFarAddress = unix.NLMSG_HDRLEN + 24 // idiag_dst
)

// refusals hears of the connections to one address that were refused.
type refusals struct {
	file   *os.File
	buffer []byte
}

// hearRefusals listens to the kernel's notice of each TCP socket that goes away, which any account may; the kernel's filter passes the
// ones whose far end is addr.
func hearRefusals(addr netip.Addr) (*refusals, error) {
	fd, err := unix.Socket(unix.AF_NETLINK, unix.SOCK_RAW|unix.SOCK_CLOEXEC|unix.SOCK_NONBLOCK, unix.NETLINK_SOCK_DIAG)
	if err != nil {
		return nil, fmt.Errorf("the kernel's socket notices: %w", err)
	}
	four := addr.As4()
	filter := []unix.SockFilter{
		{Code: unix.BPF_LD | unix.BPF_W | unix.BPF_ABS, K: diagFarAddress},
		{Code: unix.BPF_JMP | unix.BPF_JEQ | unix.BPF_K, Jf: 1, K: binary.BigEndian.Uint32(four[:])},
		{Code: unix.BPF_RET | unix.BPF_K, K: 1 << 16},
		{Code: unix.BPF_RET | unix.BPF_K},
	}
	err = unix.SetsockoptSockFprog(fd, unix.SOL_SOCKET, unix.SO_ATTACH_FILTER, &unix.SockFprog{Len: uint16(len(filter)), Filter: &filter[0]}) //nolint:gosec // four
	if err == nil {
		err = unix.Bind(fd, &unix.SockaddrNetlink{Family: unix.AF_NETLINK, Groups: tcpDestroyed})
	}
	if err != nil {
		_ = unix.Close(fd)
		return nil, fmt.Errorf("the kernel's socket notices: %w", err)
	}
	return &refusals{file: os.NewFile(uintptr(fd), "socket notices"), buffer: make([]byte, 64<<10)}, nil //nolint:gosec // a descriptor
}

func (r *refusals) Close() { _ = r.file.Close() }

// next waits for a refusal and returns its port, 0 where the kernel does not say: a connect that waited for its answer has lost it.
func (r *refusals) next() (int, error) {
	for {
		n, err := r.file.Read(r.buffer)
		if errors.Is(err, unix.ENOBUFS) {
			continue // notices were lost; the next connection says it again
		}
		if err != nil {
			return 0, err //nolint:wrapcheck // closed
		}
		if port, refused := refusedPort(r.buffer[:n]); refused {
			return port, nil
		}
	}
}

// refusedPort reads the notice of a socket that went away: one that never had a byte acknowledged, its SYN included, was refused.
func refusedPort(b []byte) (int, bool) {
	const attributes = unix.NLMSG_HDRLEN + diagMessage
	if len(b) < attributes || binary.NativeEndian.Uint16(b[4:]) != diagByFamily || b[unix.NLMSG_HDRLEN] != unix.AF_INET {
		return 0, false
	}
	for rest := b[attributes:]; len(rest) >= 4; {
		size := int(binary.NativeEndian.Uint16(rest))
		if size < 4 || size > len(rest) {
			break
		}
		if binary.NativeEndian.Uint16(rest[2:]) == diagInfo && size >= 4+infoBytesAcked+8 {
			return int(diagEnd(b[unix.NLMSG_HDRLEN:], 1).Port()), binary.NativeEndian.Uint64(rest[4+infoBytesAcked:]) == 0
		}
		rest = rest[min(len(rest), (size+3)&^3):]
	}
	return 0, false
}

// server is a host at a port.
type server struct {
	host string
	port int
}

// relayed says whether a name leads to the relay: not this machine's own, the local network's, or an address's name.
func relayed(name string) bool {
	return strings.Contains(name, ".") && !strings.HasSuffix(name, ".local") && !strings.HasSuffix(name, ".arpa")
}

// hostText says that a name is written as host names are. The device chooses it, and a person's terminal shows it.
var hostText = regexp.MustCompile(`^[a-z0-9_.-]{1,253}$`)

// serverOf is the server of a URL the app asked for by name.
func serverOf(text string) (server, bool) {
	u, err := url.Parse(text)
	if err != nil {
		return server{}, false
	}
	host := strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))
	if _, err = netip.ParseAddr(host); err == nil || !relayed(host) || !hostText.MatchString(host) {
		return server{}, false
	}
	port, known := map[string]int{"https": 443, "http": 80, "wss": 443, "ws": 80}[strings.ToLower(u.Scheme)]
	if u.Port() != "" {
		port, err = strconv.Atoi(u.Port())
		known = err == nil
	}
	return server{host, port}, known && port > 0 && port <= 65535
}

// serversIn reads lines of the app's log: the servers that answered the app, and the ones it could not connect to.
func serversIn(text []byte) (reached, missed []server) {
	for line := range strings.Lines(string(text)) {
		var row struct {
			Kind   string `json:"kind"`
			Origin string `json:"origin"`
			URL    string `json:"url"`
			Code   int    `json:"code"`
		}
		if json.Unmarshal([]byte(line), &row) != nil {
			continue
		}
		switch {
		case row.Kind == "http-origin":
			if s, ok := serverOf(row.Origin); ok {
				reached = append(reached, s)
			}
		case row.Kind == "http-failure" && row.Code == cannotConnect:
			if s, ok := serverOf(row.URL); ok {
				missed = append(missed, s)
			}
		}
	}
	return reached, missed
}

// appLog reads what is new in the app's log.
type appLog struct {
	logs          *hostfacts.LogReads
	frames        model.GuestPath
	device, inode uint64 // the log read last
	read          int64  // how far
	mu            sync.Mutex
}

// unread is what was written since the last call, whole lines, at most logTail of it.
func (l *appLog) unread(ctx context.Context) []byte {
	l.mu.Lock()
	defer l.mu.Unlock()
	log, err := l.logs.Open(ctx, l.frames, consoleLog)
	if err != nil {
		return nil
	}
	defer func() { _ = log.Close() }()
	if device, inode := log.Identity(); device != l.device || inode != l.inode || l.read > log.Size() {
		l.device, l.inode, l.read = device, inode, 0 // another log: the app was started again
	}
	from := max(l.read, log.Size()-logTail)
	text := make([]byte, log.Size()-from)
	n, _ := log.ReadAt(text, from)
	text = text[:bytes.LastIndexByte(text[:n], '\n')+1]
	l.read = from + int64(len(text))
	return text
}

// hear passes each refused connection of the device on to the keeper, by its server's name, until ctx ends. The kernel says that one was
// refused and mostly its port; for Apple's own networking, which it does not, the app's log says it.
func (k *keeper) hear(ctx context.Context) {
	addr, err := netip.ParseAddr(k.addr)
	if err != nil {
		return
	}
	heard, err := hearRefusals(addr)
	if err != nil {
		return // a refused port then goes unnamed; carried.refused never counted it
	}
	log, relay, wait := k.log, k.relay, k.nameWait
	context.AfterFunc(ctx, heard.Close)
	go func() {
		var named time.Time
		for {
			port, err := heard.next()
			if err != nil {
				return
			}
			names := relay.askedWithin(askedOnce)
			if len(names) == 0 || relay.link.Load().network.Offline {
				continue
			}
			name := names[len(names)-1]
			found := []server{{name, port}}
			if port == 0 {
				if found = missedIn(ctx, log, wait); len(found) > 0 {
					named = time.Now()
				} else if time.Since(named) < 2*wait {
					continue // one request tried twice, and its line was read with the one before
				} else {
					found = []server{{name, 0}}
				}
			}
			for _, s := range found {
				select {
				case k.missed <- missed{server: s}:
				case <-ctx.Done():
					return
				}
			}
		}
	}()
}

// missedIn waits for the app's log to name what it could not connect to.
func missedIn(ctx context.Context, log *appLog, wait time.Duration) []server {
	ctx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	pause := sampler.Doubling(sampler.RefusalNamed, 10*time.Millisecond, 200*time.Millisecond)
	for {
		if _, missed := serversIn(log.unread(ctx)); len(missed) > 0 {
			return missed
		}
		if pause.Wait(ctx) != nil {
			return nil
		}
	}
}

// openKnown opens the ports the device already uses, so that its first request under the conditions gets through: those of the servers
// that answered the app, by its log, and of the connections it holds. One that cannot be opened is said when the device asks for it.
func (k *keeper) openKnown(ctx context.Context) {
	reached, _ := serversIn(k.log.unread(ctx))
	for _, far := range outside(cgroupID(k.want.Cgroup), k.relays) {
		if at, err := netip.ParseAddrPort(far); err == nil && !at.Addr().IsLoopback() { // UDP's has a suffix; localhost is no name's
			reached = append(reached, server{port: int(at.Port())})
		}
	}
	for _, s := range reached {
		if k.openPort(ctx, s.port) != nil {
			return
		}
	}
}

// missed is a server the device could not reach, and why where no port is to be opened for it.
type missed struct {
	why string
	server
}

// wasRefused opens the port of a server the device could not connect to, and says so in the keeper's answer.
func (k *keeper) wasRefused(ctx context.Context, s missed) {
	why := s.why
	switch {
	case why != "":
	case k.carries(s.port):
		return // it was opened since
	case s.port == 0:
		why = "the port is not known"
	default:
		if err := k.openPort(ctx, s.port); err != nil {
			why = err.Error()
		}
	}
	if !hostText.MatchString(s.host) {
		return
	}
	for i := range k.refused {
		if r := &k.refused[i]; r.Host == s.host && r.Port == s.port {
			r.Times, r.Carried, r.Why = r.Times+1, why == "", why
			return
		}
	}
	if len(k.refused) < refusedMax {
		k.refused = append(k.refused, conditions.Refused{Host: s.host, Port: s.port, Times: 1, Carried: why == "", Why: why})
	}
}

var errPortsFull = fmt.Errorf("the conditions already carry %d ports, the most they can", maxPorts)
