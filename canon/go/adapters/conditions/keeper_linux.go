package conditions

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
	"frostline/cli/arbiter"
	"frostline/domain/conditions"
	"frostline/domain/model"
	"frostline/internal/events"
	"frostline/internal/sampler"
)

// The keeper is one process for one device that runs under conditions, in a systemd unit of its own that is bound to the device's
// launch unit. It holds everything conditions are made of (the name lookups, the leases, the relay, the CPU cap) and gives all of it
// back when it stops. When it is killed, systemd runs Release for it: a device is never left throttled, and never without names, by
// a keeper that is gone.

const (
	wantFile, nowFile = "want.json", "now.json"
	// tick is how often the keeper looks at the device and writes what it carried.
	tick = time.Second
	// systemWait bounds one systemctl.
	systemWait = 15 * time.Second
	// capPeriod is the CPU cap's period: a device that used its share up waits less than this for the next one. MEASURED 2026-12-22, 8
	// CPUs, 25 %: 100 ms stopped the app for 85 ms at a time.
	capPeriod = 20 * time.Millisecond
	// linger is how long the relay still answers after the network conditions ended: an app that looked a name up just before goes on
	// to the relay until its answer runs out (answerTTL), and would be refused.
	linger = 3 * answerTTL * time.Second
)

// carriedPorts are what the relay has leases for from the start: what an app mostly reaches a server by.
var carriedPorts = []int{443, 80} //nolint:gochecknoglobals // a fixed list

// Want is what a device is asked to run under, written by the core.
type Want struct {
	// ID names this request: Now answers it.
	ID     string            `json:"id"`
	Device string            `json:"device"` // "" is the device with no name
	Unit   string            `json:"unit"`   // the device's launch unit, with .service
	Cgroup string            `json:"cgroup"` // its folder
	Space  string            `json:"space"`  // the folder of the state folder that holds the device's own (dn-...)
	Names  string            `json:"names"`  // the lock a named forward's hook holds too
	Preset conditions.Preset `json:"preset"`
	Seed   uint64            `json:"seed"`
	// Scale is how many times slower than the box's the device's clocks run (up --time-scale): conditions are in the app's time.
	Scale int  `json:"scale,omitempty"`
	Off   bool `json:"off,omitempty"`
}

// Now is what is in force, written by the keeper.
type Now struct {
	Since time.Time `json:"since"`
	// Preset is nil when the device runs as normal.
	Preset *conditions.Preset `json:"preset"`
	ID     string             `json:"id"`
	// Error says why the request was not met; the device then runs as normal.
	Error string `json:"error,omitempty"`
	// Ended says why the conditions ended without being asked to.
	Ended string `json:"ended,omitempty"`
	// Outside are the connections that do not go through the relay and run at full speed.
	Outside []string `json:"outside"`
	// Refused are the servers the device could not connect to, because the relay had no lease for their port.
	Refused []conditions.Refused `json:"refused"`
	// Ports are the ones the relay has leases for.
	Ports   []int  `json:"ports"`
	Carried Counts `json:"carried"`
	Seed    uint64 `json:"seed"`
	PID     int    `json:"pid"`
	// CPUPercent is the cap in force, in percent of one CPU (0: none).
	CPUPercent float64 `json:"cpu_percent,omitempty"`
}

// readDoc reads one of the two files of a device's conditions folder.
func readDoc[T any](folder, name string) (T, error) {
	var out T
	data, err := os.ReadFile(filepath.Join(folder, name)) // #nosec G304 -- the account's own state folder
	if err != nil {
		return out, err //nolint:wrapcheck // it names the file
	}
	if err := json.Unmarshal(data, &out); err != nil {
		return out, fmt.Errorf("%s: %w", name, err)
	}
	return out, nil
}

// writeDoc replaces one of them whole.
func writeDoc(folder, name string, doc any) error {
	data, err := json.Marshal(doc)
	if err == nil {
		err = os.MkdirAll(folder, 0o700)
	}
	if err != nil {
		return err //nolint:wrapcheck // it names the folder
	}
	temporary := filepath.Join(folder, "."+name+"."+strconv.Itoa(os.Getpid()))
	if err := os.WriteFile(temporary, data, 0o600); err != nil {
		return err //nolint:wrapcheck // it names the file
	}
	return os.Rename(temporary, filepath.Join(folder, name)) //nolint:wrapcheck // it names the file
}

// Folder is a device's conditions folder under the state folder.
func Folder(state, device string) string {
	sum := sha256.Sum256([]byte("device\x00" + device))
	return filepath.Join(state, "conditions", fmt.Sprintf("%x", sum[:6]))
}

// KeeperUnit is the name of the unit a device's keeper runs in.
func KeeperUnit(folder string) string {
	return "frostline-conditions-" + filepath.Base(folder) + ".service"
}

var spaceNames = regexp.MustCompile(`^dn-[0-9a-f]{8}$`)

var unitNames = regexp.MustCompile(`^ios-linux-app-[A-Za-z0-9_.@-]+\.service$`)

var errBadWant = errors.New("this is no request of the core")

func (w *Want) check() error {
	if !unitNames.MatchString(w.Unit) || filepath.Base(w.Cgroup) != w.Unit || !spaceNames.MatchString(w.Space) || w.ID == "" {
		return errBadWant
	}
	if w.Off {
		return nil
	}
	return w.Preset.Check() //nolint:wrapcheck // words for a person
}

// beginning is enough of a command's output to say what went wrong.
func beginning(out []byte) string { return strings.TrimSpace(fmt.Sprintf("%.200s", out)) }

// system is systemctl on the account's own manager.
func system(ctx context.Context, verb string, args ...string) error {
	ctx, cancel := context.WithTimeout(ctx, systemWait)
	defer cancel()
	out, err := exec.CommandContext(ctx, "systemctl", append([]string{"--user", verb}, args...)...).CombinedOutput() // #nosec G204 -- a unit name checked by unitNames
	if err != nil {
		return fmt.Errorf("systemctl %s: %w: %s", verb, err, beginning(out))
	}
	return nil
}

// capCPU gives the device's unit a share of one CPU in percent, or with 0 takes the cap away. It goes through systemd, which owns the
// unit's cgroup and would undo a value written past it.
func capCPU(ctx context.Context, unit, cgroup string, percent float64) error {
	setBurst(cgroup, 0) // the kernel refuses a share smaller than the burst
	quota, period := "CPUQuota=", "CPUQuotaPeriodSec="
	if percent > 0 {
		quota += strconv.FormatFloat(percent, 'f', 2, 64) + "%"
		// the kernel's least quota is 1 ms: a smaller share takes a longer period
		period += strconv.FormatInt(max(capPeriod.Milliseconds(), int64(math.Ceil(100/percent))), 10) + "ms"
	}
	if err := system(ctx, "set-property", "--runtime", unit, quota, period); err != nil || percent <= 0 {
		return err
	}
	// Without a burst, a share the device could not use in its period is lost, and a busy machine makes the phone slower still.
	// MEASURED 2026-12-22, load 40, 25 %: 958 to 1341 rounds of work a second without, 1404 to 1450 with one share's burst.
	setBurst(cgroup, int64(percent/100*float64(capRead(cgroup).period)))
	return nil
}

// setBurst lets a device use what it could not of its last share, in microseconds. systemd has no word for it; a kernel without it
// keeps the cap as it is.
func setBurst(cgroup string, micros int64) {
	_ = os.WriteFile(filepath.Join(cgroup, "cpu.max.burst"), []byte(strconv.FormatInt(micros, 10)), 0) // #nosec G306 -- a kernel file that is there
}

// upkeep is what the device's own processes take of the share beside the app, in percent of one CPU. MEASURED 2026-12-22, 8 CPUs, fixed
// work in a React Native app against about 7,000 rounds a second on a quiet machine: 55 % gave 1/2.1, 30 % 1/4.1; without it, 25 % gave
// 1/4.9.
const upkeep = 5

// capPercent is the share of one CPU with which the app gets SLOWER times less work done.
func capPercent(slower float64) float64 { return 100/slower + upkeep }

// cpuCap is what the kernel enforces on a cgroup: a share of one CPU in percent (0: none) in each period of so many microseconds.
type cpuCap struct {
	percent float64
	period  int64
}

func capRead(cgroup string) cpuCap {
	data, err := os.ReadFile(filepath.Join(cgroup, "cpu.max")) // #nosec G304 -- the device unit's cgroup
	if err != nil {
		return cpuCap{}
	}
	var quota float64
	var period int64
	if n, _ := fmt.Sscanf(string(data), "%f %d", &quota, &period); n != 2 || period <= 0 {
		return cpuCap{} // "max"
	}
	return cpuCap{percent: quota / float64(period) * 100, period: period}
}

type keeper struct {
	// lease and setCap are the two things the box does for the keeper; a test stands in for them.
	lease  func(ctx context.Context, device, id string, port int) (*arbiter.Lease, error)
	setCap func(ctx context.Context, unit, cgroup string, percent float64) error
	relay  *Relay
	names  *Names
	log    *appLog
	deaf   context.CancelFunc // ends hear
	lost   chan struct{}
	missed chan missed // what hear and the relay heard
	freed  time.Time   // when the network conditions ended
	folder string
	addr   string
	leases []*arbiter.Lease
	// refused are the servers the device could not connect to since the last request.
	refused  []conditions.Refused
	want     Want
	now      Now
	linger   time.Duration
	nameWait time.Duration
	capped   bool
}

// deviceFolder is the device's own folder STATE/SPACE/p, STATE being what holds the conditions folders.
func deviceFolder(folder, space string) string {
	return filepath.Join(filepath.Dir(filepath.Dir(folder)), space, "p")
}

func (k *keeper) device() string { return deviceFolder(k.folder, k.want.Space) }

func newKeeper(folder string) *keeper {
	return &keeper{folder: folder, linger: linger, nameWait: nameWait, lost: make(chan struct{}, maxPorts), missed: make(chan missed, refusedMax), lease: (&arbiter.Client{}).Lease, setCap: capCPU}
}

// Main is `frostline-core conditions keep|release FOLDER`: what the kit's conditions tool becomes inside a device's conditions unit, in
// the account's device namespace.
func Main(what, folder string) int {
	run := Keep
	switch what {
	case "keep":
	case "release":
		run = Release
	default:
		return 2
	}
	if err := run(context.Background(), folder); err != nil {
		_, _ = os.Stderr.WriteString("frostline-core: conditions: " + err.Error() + "\n")
		return 1
	}
	return 0
}

// Keep runs a device's keeper until the device ends, nothing is in force any more, or it is told to stop.
func Keep(ctx context.Context, folder string) error {
	ctx, cancel := signal.NotifyContext(ctx, unix.SIGTERM, unix.SIGINT)
	defer cancel()
	return newKeeper(folder).run(ctx)
}

func (k *keeper) run(ctx context.Context) error {
	watch, err := events.WatchPath(k.folder, events.FilesMade) // before the first read: no request is missed
	if err != nil {
		return err //nolint:wrapcheck // it names the folder
	}
	defer watch.Close()
	k.apply(ctx)
	defer k.undo(context.WithoutCancel(ctx))
	beat, stop := context.WithCancel(ctx)
	defer stop()
	looks := make(chan struct{}, 1)
	go sampler.Heartbeat(beat, sampler.ConditionsKept, tick, func() {
		select {
		case looks <- struct{}{}:
		default:
		}
	})
	for {
		select {
		case <-ctx.Done():
			k.end(ctx, "")
			return nil
		case <-watch.Changes():
			if want, err := readDoc[Want](k.folder, wantFile); err != nil || want.ID == k.now.ID {
				continue // this keeper's own answer: another look would write another
			}
			k.apply(ctx)
		case <-k.lost: // the service took a lease's rules away: the device's connections would be refused
			k.dropNetwork()
			k.end(ctx, "the forward lease ended")
			return nil
		case s := <-k.missed:
			k.wasRefused(ctx, s)
		case <-looks:
		}
		if cgroupID(k.want.Cgroup) == 0 {
			k.end(ctx, "the device went down")
			return nil
		}
		if k.now.Preset == nil && (k.relay == nil || k.relay.Counts().Open == 0 && time.Since(k.freed) > k.linger) {
			k.end(ctx, k.now.Ended)
			return nil
		}
		if k.names != nil && !k.names.Installed() { // the device's DNS daemon started again
			k.names.Close()
			k.names = nil
			if err := k.holdNames(ctx); err != nil {
				k.end(ctx, "the device's name lookups could not be held: "+err.Error())
				return nil
			}
		}
		k.look()
	}
}

// apply reads the request and puts it in force. A request that cannot be met whole leaves the device as normal, and says why.
func (k *keeper) apply(ctx context.Context) {
	want, err := readDoc[Want](k.folder, wantFile)
	if err == nil {
		err = want.check()
	}
	if err != nil {
		k.undo(ctx)
		k.now = Now{ID: want.ID, Error: err.Error(), PID: os.Getpid(), Outside: []string{}}
		k.write()
		return
	}
	k.want, k.refused = want, nil
	k.now = Now{ID: want.ID, Since: time.Now().UTC(), Seed: want.Seed, PID: os.Getpid(), Outside: []string{}}
	if want.Off {
		k.undo(ctx)
		k.look()
		return
	}
	if err = k.network(ctx); err == nil {
		err = k.cpu(ctx)
	}
	if err != nil {
		k.undo(ctx)
		k.now.Error = err.Error()
		k.look()
		return
	}
	k.now.Preset = &want.Preset
	k.look()
}

func (k *keeper) cpu(ctx context.Context) error {
	percent := 0.0
	if k.want.Preset.CPU() {
		percent = capPercent(k.want.Preset.Slower) / float64(max(1, k.want.Scale))
	}
	if percent == 0 && !k.capped {
		return nil
	}
	k.capped = true
	if err := k.setCap(ctx, k.want.Unit, k.want.Cgroup, percent); err != nil {
		return err
	}
	k.capped = percent > 0
	return nil
}

func (k *keeper) network(ctx context.Context) error {
	n := k.want.Preset.Network
	if n == nil {
		k.freeNetwork()
		return nil
	}
	if k.relay == nil {
		k.relay = NewRelay()
		k.relay.nameless = func(s server, names int) {
			select {
			case k.missed <- missed{server: s, why: fmt.Sprintf("the connection does not say which of %d names it is for", names)}:
			default: // the answer is full of them already
			}
		}
	}
	if len(k.leases) == 0 {
		if err := k.listen(ctx); err != nil {
			return err
		}
	}
	k.openKnown(ctx)
	if k.names == nil {
		if err := k.holdNames(ctx); err != nil {
			return err
		}
	}
	k.relay.Set(*n, k.want.Seed, k.want.Scale)
	return nil
}

// listen takes the first leases, and hears from then on what the device's address refuses.
func (k *keeper) listen(ctx context.Context) error {
	for _, port := range carriedPorts {
		if err := k.openPort(ctx, port); err != nil {
			return fmt.Errorf("the relay needs port %d of the device's address: %w", port, err)
		}
	}
	k.log = &appLog{logs: &hostfacts.LogReads{State: filepath.Dir(filepath.Dir(k.folder)), UID: uint32(os.Getuid())}, //nolint:gosec // an account
		frames: model.NewGuestPath(filepath.Join(k.device(), "frames"))}
	hearing, deaf := context.WithCancel(context.WithoutCancel(ctx))
	k.deaf = deaf
	k.hear(hearing)
	return nil
}

// relays says that a far end is the relay's.
func (k *keeper) relays(far netip.AddrPort) bool {
	return far.Addr().String() == k.addr && k.carries(int(far.Port()))
}

func (k *keeper) carries(port int) bool {
	return slices.ContainsFunc(k.leases, func(l *arbiter.Lease) bool { return l.Port == port })
}

// openPort takes a lease: from then on the device's address answers at port, and the relay carries what connects.
func (k *keeper) openPort(ctx context.Context, port int) error {
	if k.carries(port) {
		return nil
	}
	if len(k.leases) >= maxPorts {
		return errPortsFull
	}
	lease, err := k.lease(ctx, k.want.Device, "conditions-"+strconv.Itoa(port), port)
	if err != nil {
		return err
	}
	k.leases, k.addr = append(k.leases, lease), lease.Addr
	go func() {
		lease.Wait()
		k.lost <- struct{}{}
	}()
	cgroup := k.want.Cgroup
	go k.relay.Serve(context.WithoutCancel(ctx), lease.Listener, port, func(c net.Conn) bool {
		uid, from, ok := peerOf(c, port)
		return ok && int(uid) == os.Getuid() && from == cgroupID(cgroup)
	})
	return nil
}

func (k *keeper) holdNames(ctx context.Context) error {
	ctx = context.WithoutCancel(ctx) // a lookup lives as long as the names are held
	relay, addr := k.relay, k.addr
	names, err := HoldNames(k.device(), k.want.Names, func(name string, address bool) (func() string, bool) { //nolint:contextcheck // it holds them until Close
		if !relayed(name) || !address && !relay.link.Load().network.Offline {
			return nil, true
		}
		return func() string { return relay.lookup(ctx, name, addr) }, false
	})
	if err != nil {
		return err
	}
	k.names = names
	return nil
}

// lookup is a name's answer after the round trip it costs, or none when the device is offline.
func (r *Relay) lookup(ctx context.Context, name, addr string) string {
	r.counts.lookups.Add(1)
	l := r.link.Load()
	if l.network.Offline {
		return ""
	}
	r.ask(name)
	r.holdUntil(ctx, time.Now().Add(l.roundTrip()))
	if r.link.Load().network.Offline {
		return ""
	}
	return addr
}

// freeNetwork ends the network conditions: lookups go to the daemon again, and connections already open go on at full speed until
// they close by themselves.
func (k *keeper) freeNetwork() {
	if k.relay != nil {
		k.relay.Set(conditions.Network{}, 0, 1) // first: closing the names waits for the lookups on their way, and this ends their wait
	}
	if k.names != nil {
		k.names.Close()
		k.names, k.freed = nil, time.Now()
	}
}

func (k *keeper) dropNetwork() {
	k.freeNetwork()
	if k.deaf != nil {
		k.deaf()
	}
	for _, l := range k.leases {
		l.Close()
	}
	k.leases = nil
}

func (k *keeper) undo(ctx context.Context) {
	k.freeNetwork()
	if k.capped {
		if err := k.setCap(ctx, k.want.Unit, k.want.Cgroup, 0); err != nil && cgroupID(k.want.Cgroup) != 0 {
			k.now.Error = err.Error()
		} else {
			k.capped = false
		}
	}
	k.now.Preset = nil
}

func (k *keeper) look() {
	if k.relay != nil {
		k.now.Carried = k.relay.Counts()
	}
	k.now.CPUPercent = capRead(k.want.Cgroup).percent
	k.now.Outside, k.now.Refused, k.now.Ports = []string{}, []conditions.Refused{}, []int{}
	if k.now.Preset != nil && k.now.Preset.Network != nil {
		k.now.Outside = outside(cgroupID(k.want.Cgroup), k.relays)
		k.now.Refused = append(k.now.Refused, k.refused...)
		for _, l := range k.leases {
			k.now.Ports = append(k.now.Ports, l.Port)
		}
		slices.Sort(k.now.Ports)
	}
	k.write()
}

func (k *keeper) write() { _ = writeDoc(k.folder, nowFile, k.now) }

// end gives everything back, whatever ended the keeper.
func (k *keeper) end(ctx context.Context, why string) {
	k.undo(context.WithoutCancel(ctx))
	k.now.Ended = why
	k.look()
}

// Release gives a device back what a keeper that is gone held: its lookups and its CPU. systemd runs it after every end of a
// keeper's unit; after an orderly one there is nothing left to do.
func Release(ctx context.Context, folder string) error { return release(ctx, folder, capCPU) }

func release(ctx context.Context, folder string, setCap func(context.Context, string, string, float64) error) error {
	want, err := readDoc[Want](folder, wantFile)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if bad := want.check(); bad != nil {
		return bad
	}
	ended := "the device went down" // and everything with it, but for the record
	if cgroupID(want.Cgroup) != 0 {
		ended = "the process that kept the conditions ended; the device runs as normal again"
		err = RepairNames(deviceFolder(folder, want.Space), want.Names)
		if capRead(want.Cgroup).percent > 0 {
			err = errors.Join(err, setCap(ctx, want.Unit, want.Cgroup, 0))
		}
	}
	now, readErr := readDoc[Now](folder, nowFile)
	if readErr == nil && now.Preset != nil {
		now.Preset, now.Outside, now.CPUPercent = nil, []string{}, capRead(want.Cgroup).percent
		now.Refused, now.Ports = []conditions.Refused{}, []int{}
		now.Ended = ended
		if err != nil {
			now.Error = err.Error()
		}
		err = errors.Join(err, writeDoc(folder, nowFile, now))
	}
	return err
}
