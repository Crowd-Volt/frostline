package conditions

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/netip"
	"net/url"
	"path/filepath"
	"slices"
	"strconv"
	"strings"

	"frostline/adapters/hostfacts"
	"frostline/domain/conditions"
	"frostline/domain/model"
)

// A host name leads the device to its own address, where the relay answers at the ports it has leases for and the box's guard refuses
// every other. A lease is the root service's work, so only a request of a person's takes one: for 443 and 80, for the ports it names, and
// once for what the app is seen to use at that moment. Nothing the app does later opens a port. The answer names what it could not reach.

const (
	// maxPorts bounds the ports of one device; each takes one of the account's eight forward leases.
	maxPorts = 2 + conditions.MaxPorts
	// logTail is how much of the end of the app's log is read.
	logTail = 256 << 10
	// consoleLog is where the runtime writes a React Native app's requests: each origin that answered, each request that failed.
	consoleLog = "frostline-js-console.log"
	// cannotConnect is NSURLErrorCannotConnectToHost.
	cannotConnect = -1004
)

// carriedPorts are what an app mostly reaches a server by.
var carriedPorts = []int{443, 80} //nolint:gochecknoglobals // a fixed list

// server is a host at a port.
type server struct {
	host string
	port int
}

// relayed says whether a name leads to the relay: not an address, this machine's own, the local network's, or an address's name.
func relayed(name string) bool {
	_, err := netip.ParseAddr(name)
	return err != nil && strings.Contains(name, ".") && !strings.HasSuffix(name, ".localhost") && !strings.HasSuffix(name, ".local") &&
		!strings.HasSuffix(name, ".arpa")
}

// serverOf is the server of a URL the app asked for by name.
func serverOf(text string) (server, bool) {
	u, err := url.Parse(text)
	if err != nil {
		return server{}, false
	}
	host := strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))
	port, known := map[string]int{"https": 443, "http": 80, "wss": 443, "ws": 80}[strings.ToLower(u.Scheme)]
	if u.Port() != "" {
		port, err = strconv.Atoi(u.Port())
		known = err == nil
	}
	return server{host, port}, known && port > 0 && port <= 65535 && relayed(host) && hostText.MatchString(host)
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
}

// unread is what was written since the last call, whole lines, at most logTail of it.
func (l *appLog) unread(ctx context.Context) []byte {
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

func (k *keeper) newLog(uid uint32) *appLog {
	return &appLog{logs: &hostfacts.LogReads{State: filepath.Dir(filepath.Dir(k.folder)), UID: uid}, frames: model.NewGuestPath(filepath.Join(k.device(), "frames"))}
}

// wanted are the ports a preset's network carries.
func wanted(p *conditions.Preset) []int { return slices.Concat(carriedPorts, p.Ports) }

// room says that the keeper can carry a preset's ports beside the ones it holds. The service takes a lease back only when the process
// that has it ends, so a keeper without room ends, and the request is the next one's.
func (k *keeper) room(p *conditions.Preset) bool {
	held := len(k.leases)
	for _, port := range wanted(p) {
		if !k.carries(port) {
			held++
		}
	}
	return p.Network == nil || held <= maxPorts
}

// openPorts has the relay carry 443, 80 and the ports the person named, all of them or none, and while there is room the ones the app uses.
func (k *keeper) openPorts(ctx context.Context) error {
	for _, port := range wanted(&k.want.Preset) {
		if err := k.openPort(ctx, port); err != nil {
			return fmt.Errorf("port %d of the device's address could not be carried: %w", port, err)
		}
	}
	if k.want.Preset.Network.Offline {
		return nil
	}
	for _, port := range k.used(ctx) {
		if len(k.leases) < maxPorts {
			_ = k.openPort(ctx, port) // it may be another's: the app's next try is then in the answer
		}
	}
	return nil
}

// used are the ports the app is seen to use: of the connections the device holds, and of the servers that answered, by the app's log, the
// last ones first. An app can write any number of them there, so only a few are tried.
func (k *keeper) used(ctx context.Context) []int {
	var out []int
	add := func(port int) {
		if !k.carries(port) && !slices.Contains(out, port) && len(out) < 2*conditions.MaxPorts {
			out = append(out, port)
		}
	}
	for _, far := range outside(cgroupID(k.want.Cgroup), k.relays) {
		if at, err := netip.ParseAddrPort(far); err == nil && !at.Addr().IsLoopback() { // UDP's has a suffix; localhost is no name's
			add(int(at.Port()))
		}
	}
	reached, _ := serversIn(k.log.unread(ctx))
	for _, s := range slices.Backward(reached) {
		add(s.port)
	}
	return out
}

// nameRefused adds to the answer what the app's log says it could not connect to since the last look, at a port the relay does not carry.
func (k *keeper) nameRefused(ctx context.Context) {
	if k.now.Preset == nil || k.now.Preset.Network == nil || k.now.Preset.Network.Offline {
		return
	}
	_, missed := serversIn(k.log.unread(ctx))
	for _, s := range missed {
		if !k.carries(s.port) {
			k.relay.note(s.host, s.port, "these conditions do not carry port "+strconv.Itoa(s.port))
		}
	}
}
