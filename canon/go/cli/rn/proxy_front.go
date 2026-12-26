package rn

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"io"
	"net"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// AdapterPrewarm is the adapter's prewarm limit: it leaves time for the launch before the adapter's 540 s receipt deadline.
const AdapterPrewarm = 400 * time.Second

// logCap is how many lines the front log takes before it drops the unforced ones.
const logCap = 50000

// eventCap is how many rows the events file takes.
const eventCap = 200

// PrewarmLimit is FRONT_PREWARM_S (default 600 s): how long the front lets Metro build the first bundle.
func PrewarmLimit() time.Duration { return envSeconds("FRONT_PREWARM_S", 600) }

func envSeconds(name string, def float64) time.Duration {
	return time.Duration(envFloat(name, def) * float64(time.Second))
}

func envFloat(name string, def float64) float64 {
	if v := os.Getenv(name); v != "" {
		if f, err := strconv.ParseFloat(strings.TrimSpace(v), 64); err == nil {
			return f
		}
	}
	return def
}

func envInt(name string, def int) int {
	if v := os.Getenv(name); v != "" {
		if n, ok := pyInt([]byte(v), 10); ok {
			return int(n)
		}
	}
	return def
}

// tunables are the FRONT_* environment settings, read once when the front is made.
type tunables struct {
	manifestWait       time.Duration // FRONT_MANIFEST_WAIT_S: how long a manifest request waits for Metro before a held copy answers
	manifestServe      float64       // FRONT_MANIFEST_SERVE_S: the staleness window, seconds
	manifestRevalidate float64       // FRONT_MANIFEST_REVALIDATE_S: seconds between revalidations of one key
	manifestFetch      time.Duration // FRONT_MANIFEST_FETCH_S: the front's own manifest deadline
	health             time.Duration // FRONT_HEALTH_S: the health loop's period
	prewarm            time.Duration // FRONT_PREWARM_S
	maxVariants        int           // FRONT_MANIFEST_MAX_VARIANTS
	maxBytes           int           // FRONT_MANIFEST_MAX_BYTES: the whole hold
	maxBody            int           // FRONT_MANIFEST_MAX_BODY: one copy
}

func tunablesFromEnv() tunables {
	return tunables{
		manifestWait:       envSeconds("FRONT_MANIFEST_WAIT_S", 4),
		manifestServe:      envFloat("FRONT_MANIFEST_SERVE_S", 600),
		manifestRevalidate: envFloat("FRONT_MANIFEST_REVALIDATE_S", 20),
		manifestFetch:      envSeconds("FRONT_MANIFEST_FETCH_S", 90),
		health:             envSeconds("FRONT_HEALTH_S", 15),
		prewarm:            PrewarmLimit(),
		maxVariants:        envInt("FRONT_MANIFEST_MAX_VARIANTS", 24),
		maxBytes:           envInt("FRONT_MANIFEST_MAX_BYTES", 8<<20),
		maxBody:            envInt("FRONT_MANIFEST_MAX_BODY", 2<<20),
	}
}

// FrontConfig is what one Metro front serves and where it writes.
type FrontConfig struct {
	UpstreamHost string // a loopback IPv4 address (default 127.0.0.1)
	PublicHost   string // the address the device dials; may be set later with SetPublicHost
	LogPath      string // the front log
	EventsPath   string // the metro events rows for `frostline logs` (empty: none)
	PrewarmPath  string // the prewarm receipt (empty: no bundle prewarm)
	ReadyPath    string // the ready signal file (empty: none)
	UpstreamPort int    // the Metro port
}

// wsSink is one /message socket the front holds open itself.
type wsSink struct {
	conn net.Conn
	path string
	mu   sync.Mutex
}

// close sends a close frame with an RFC 6455 status code.
func (s *wsSink) close(code uint16) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	_, err := s.conn.Write(binary.BigEndian.AppendUint16([]byte{0x88, 0x02}, code))
	return err //nolint:wrapcheck // a socket error ends the socket, like the Python's raised OSError
}

// frontApp is what the app's own requests came to.
type frontApp struct {
	manifest, bundle, prewarm *odict
	changed                   chan struct{}     // closed, and replaced, whenever the bundle record changes: what a reload waits on
	bundles                   map[string]string // the path asked for each bundle, by its name: what Metro knows its lines by (noteBundle)
	lastBundle                string
	debugger                  string // what the app calls itself to Metro's debugger (noteDebugger)
	bundleActive              int
}

// Front is the Metro packager front: it answers the device's packager connections, relays them to Metro on this machine,
// holds the Expo manifest so a slow Metro does not fail the dev launcher, and keeps the front's files.
type Front struct {
	base           context.Context
	random         io.Reader
	peerUID        func(net.Conn) (uint32, bool)
	metroEnd       func() int64 // where the log of a Metro of ours ends now; nil: nobody asks
	now            func() time.Time
	ready          *odict
	upAnswering    *bool  // Python UPSTREAM_STATE['answering']: nil until the first connection attempt
	upError        string // its 'error' ("" for None)
	stats          map[string]int
	messageSockets map[net.Conn]*wsSink
	manifests      map[string]*manifestRec
	revalidating   map[string]float64
	fetching       map[string]float64
	cancel         context.CancelFunc
	app            frontApp
	upstreamHost   string
	publicHost     string
	logPath        string
	eventsPath     string
	prewarmPath    string
	readyPath      string
	manOrder       []string
	tun            tunables
	wg             sync.WaitGroup
	upstreamPort   int
	loadedFrom     int64 // where Metro's log ended when the app last asked for its JavaScript
	relayedMessage int
	evN            int
	logMu          sync.Mutex
	msMu           sync.Mutex
	evMu           sync.Mutex
	manMu          sync.Mutex
	hostMu         sync.Mutex
}

// NewFront makes a front for one Metro. Close ends its background work.
func NewFront(cfg FrontConfig) *Front { //nolint:gocritic // hugeParam: the session code passes the config by value
	host := cfg.UpstreamHost
	if host == "" {
		host = "127.0.0.1"
	}
	public := cfg.PublicHost
	if public == "" {
		public = "127.0.0.1"
	}
	base, cancel := context.WithCancel(context.Background())
	f := &Front{
		base: base, cancel: cancel, random: rand.Reader, now: time.Now,
		ready: newOdict(kv{k: "state", v: "waiting"}, kv{k: "detail", v: "the front has not fetched the manifest yet"}, kv{k: "at", v: nil}),
		stats: map[string]int{"lines": 0, "dropped": 0, "ws_open": 0, "ws_active": 0, "ws_frames": 0, "http": 0,
			"passthrough_js": 0, "errors": 0, "reload_sent": 0, "streamed": 0, "ws_relayed": 0, "upstream_refused": 0},
		messageSockets: map[net.Conn]*wsSink{},
		manifests:      map[string]*manifestRec{},
		revalidating:   map[string]float64{},
		fetching:       map[string]float64{},
		upstreamHost:   host, upstreamPort: cfg.UpstreamPort, publicHost: public,
		logPath: cfg.LogPath, eventsPath: cfg.EventsPath, prewarmPath: cfg.PrewarmPath, readyPath: cfg.ReadyPath,
		tun: tunablesFromEnv(),
	}
	if peerCheck {
		f.peerUID = defaultPeerUID
	}
	return f
}

// Close cancels the front's background fetches and waits for them.
func (f *Front) Close() {
	f.cancel()
	f.wg.Wait()
}

// background runs fn like the Python daemon threads, ending with the front.
func (f *Front) background(fn func(ctx context.Context)) {
	f.wg.Add(1)
	go func() {
		defer f.wg.Done()
		fn(f.base)
	}()
}

// SetPublicHost names the address the device dials this front at (its forward address on a laptop).
func (f *Front) SetPublicHost(host string) {
	f.hostMu.Lock()
	f.publicHost = host
	f.hostMu.Unlock()
}

func (f *Front) public() string {
	f.hostMu.Lock()
	defer f.hostMu.Unlock()
	return f.publicHost
}

// UpstreamName is the Metro address, host:port.
func (f *Front) UpstreamName() string {
	return f.upstreamHost + ":" + strconv.Itoa(f.upstreamPort)
}

// clock is time.time().
func (f *Front) clock() float64 { return float64(f.now().UnixNano()) / 1e9 }

// log appends one line to the front log; past logCap only forced lines are written.
func (f *Front) log(line string, force bool) {
	f.logMu.Lock()
	defer f.logMu.Unlock()
	if f.stats["lines"] >= logCap && !force {
		f.stats["dropped"]++
		return
	}
	f.stats["lines"]++
	if f.logPath == "" {
		return
	}
	_ = appendPrivate(f.logPath, []byte(strconv.FormatFloat(f.clock(), 'f', 3, 64)+" "+line+"\n"))
}

func (f *Front) count(pairs ...kv) {
	f.logMu.Lock()
	for _, p := range pairs {
		n, _ := p.v.(int)
		f.stats[p.k] += n
	}
	f.logMu.Unlock()
}

// Stats writes the stats line: every counter, sorted by name.
func (f *Front) Stats() {
	f.logMu.Lock()
	names := make([]string, 0, len(f.stats))
	for k := range f.stats {
		names = append(names, k)
	}
	sort.Strings(names)
	parts := make([]string, len(names))
	for i, k := range names {
		parts[i] = k + "=" + strconv.Itoa(f.stats[k])
	}
	f.logMu.Unlock()
	f.log("stats "+strings.Join(parts, " "), true)
}

// event is one row for `frostline logs` (the run's metro events): the app's own launcher logs nothing for these.
func (f *Front) event(level, message string) {
	f.log("event "+level+" "+message, true)
	if f.eventsPath == "" {
		return
	}
	f.evMu.Lock()
	defer f.evMu.Unlock()
	if f.evN >= eventCap {
		return
	}
	f.evN++
	row := newOdict(kv{k: "t", v: pyRound(f.clock(), 3)}, kv{k: "level", v: level}, kv{k: "kind", v: "metro"},
		kv{k: "message", v: cut(message, 1000)})
	_ = appendPrivate(f.eventsPath, []byte(dumps(row)+"\n"))
}

// pulseBundle wakes everyone waiting on the bundle record. The caller holds logMu.
func (f *Front) pulseBundle() {
	if f.app.changed != nil {
		close(f.app.changed)
	}
	f.app.changed = make(chan struct{})
}

// WaitBundle returns the control status once the app's bundle request that began at or after since has ended (loaded, failed
// or error), or ok=false when ctx ends first. The bundle record's own changes wake it: nothing is polled.
func (f *Front) WaitBundle(ctx context.Context, since float64) (Answer, bool) {
	for {
		f.logMu.Lock()
		if f.app.changed == nil {
			f.app.changed = make(chan struct{})
		}
		changed := f.app.changed
		var started float64
		var state string
		if f.app.bundle != nil {
			switch v := f.app.bundle.get("started").(type) {
			case pyFloat:
				started = float64(v)
			case float64:
				started = v
			}
			state = f.app.bundle.str("state")
		}
		f.logMu.Unlock()
		if started >= since && (state == "loaded" || state == "failed" || state == "error") {
			return f.Status(), true
		}
		select {
		case <-changed:
		case <-ctx.Done():
			return nil, false
		}
	}
}

// BundleAsked says whether the app has asked for a bundle, waiting for a first request until ctx ends, or until the app did not get
// the manifest it asks for first: it then shows that error and asks for nothing more.
func (f *Front) BundleAsked(ctx context.Context) bool {
	for {
		f.logMu.Lock()
		if f.app.changed == nil {
			f.app.changed = make(chan struct{})
		}
		changed, asked := f.app.changed, f.app.bundle != nil
		refused := f.app.manifest.str("state") == "failed"
		f.logMu.Unlock()
		if asked || refused {
			return asked
		}
		select {
		case <-changed:
		case <-ctx.Done():
			return false
		}
	}
}

// appState is what the app's manifest and bundle requests came to, for the control status.
func (f *Front) appState() *odict {
	f.logMu.Lock()
	out := newOdict(kv{k: "manifest", v: cloneOrNil(f.app.manifest)}, kv{k: "bundle", v: cloneOrNil(f.app.bundle)},
		kv{k: "bundle_active", v: f.app.bundleActive}, kv{k: "prewarm", v: cloneOrNil(f.app.prewarm)})
	var answering any
	if f.upAnswering != nil {
		answering = *f.upAnswering
	}
	f.logMu.Unlock()
	now := f.clock()
	for _, k := range []string{"manifest", "bundle"} {
		rec, _ := out.get(k).(*odict)
		if rec != nil && rec.str("state") == "loading" {
			started, _ := rec.get("started").(pyFloat)
			rec.set("seconds", pyRound(now-float64(started), 1))
		}
	}
	out.set("upstream", f.UpstreamName())
	out.set("upstream_answering", answering)
	return out
}

// cloneOrNil is dict(v) if v is a dict else v (None stays None).
func cloneOrNil(o *odict) any {
	if o == nil {
		return nil
	}
	return o.clone()
}

// Status is the control 'status' reply before the session adds its own fields.
func (f *Front) Status() Answer {
	f.logMu.Lock()
	ready := f.ready.clone()
	f.logMu.Unlock()
	return map[string]any{"ok": true, "front": ready.toMap(), "app": f.appState().toMap()}
}

// Reload is the control 'reload' reply: the front's own /message sockets get the reload, and when sockets are relayed to a
// real Metro, Metro reloads them (through its message socket once the app has loaded a manifest, else POST /reload, and its
// message socket when Metro has no POST /reload).
func (f *Front) Reload() Answer {
	sent, held := f.broadcast(reloadMessage, "reload_sent")
	f.logMu.Lock()
	relayed := f.relayedMessage
	manifest := f.app.manifest
	loaded := manifest != nil && manifest.str("state") == "loaded"
	f.logMu.Unlock()
	if relayed > 0 {
		ok := false
		if loaded {
			ok = f.upstreamBroadcast(reloadUpstream)
		} else {
			// Expo's Metro has no POST /reload (404 "Not found", MEASURED 2026-12-19 on Expo SDK 58), so an Expo app that
			// loaded no manifest (a debug build without expo-dev-client) got no reload. Metro's message socket still
			// broadcasts it to every other client, the app's relayed socket included.
			ok = f.upstreamReload() || f.upstreamBroadcast(reloadUpstream)
		}
		if ok {
			sent, held = sent+relayed, held+relayed
		}
	}
	return map[string]any{"ok": sent > 0, "reload_sent": sent, "message_sockets": held}
}

// DevMenu is the control 'devmenu' reply: the dev menu opens on the front's own /message sockets and, when sockets are relayed to
// a real Metro, through Metro's message socket (Metro has no POST for it).
func (f *Front) DevMenu() Answer {
	sent, held := f.broadcast(devMenuMessage, "devmenu_sent")
	f.logMu.Lock()
	relayed := f.relayedMessage
	f.logMu.Unlock()
	if relayed > 0 && f.upstreamBroadcast(devMenuUpstream) {
		sent, held = sent+relayed, held+relayed
	}
	return map[string]any{"ok": sent > 0, "devmenu_sent": sent, "message_sockets": held}
}

// noteUpstream records the last connection attempt to Metro.
func (f *Front) noteUpstream(ok bool, errText string) {
	f.logMu.Lock()
	defer f.logMu.Unlock()
	f.upAnswering = &ok
	f.upError = errText
	if !ok {
		f.stats["upstream_refused"]++
	}
}
