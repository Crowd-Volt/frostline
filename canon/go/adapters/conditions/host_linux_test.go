package conditions

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"os"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/hostfacts"
	"frostline/domain/conditions"
	"frostline/ports"
)

// bookkeeper is the account's manager with one unit: a keeper on the stand-in device. After the keeper ends its stop hook runs for a
// while, and the name is taken until it ended.
type bookkeeper struct {
	keep   func()
	ends   time.Time
	args   []string
	busy   sync.WaitGroup // keepers that still run
	mu     sync.Mutex
	starts int
	up     bool
}

func (m *bookkeeper) state(context.Context, string) unitState {
	m.mu.Lock()
	defer m.mu.Unlock()
	switch {
	case m.up:
		return running
	case time.Now().Before(m.ends):
		return ending
	}
	return gone
}

func (m *bookkeeper) run(ctx context.Context, args []string) error {
	if m.state(ctx, "") != gone {
		return errors.New("Unit was already loaded or has a fragment file")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.up, m.args, m.starts = true, args, m.starts+1
	m.busy.Go(func() {
		m.keep()
		m.mu.Lock()
		defer m.mu.Unlock()
		m.up, m.ends = false, time.Now().Add(400*time.Millisecond)
	})
	return nil
}

func TestAPresetRightAfterOffIsTaken(t *testing.T) {
	b := newBench(t)
	units := &bookkeeper{}
	ctx, stop := context.WithCancel(t.Context())
	t.Cleanup(func() { // the last keeper answers "off" and then writes its end: the folder may go only after that
		stop()
		units.busy.Wait()
	})
	units.keep = func() {
		_ = b.again().run(ctx)
	}
	h := &Host{units: units, State: t.TempDir(), Kit: "/kit"}
	device := &hostfacts.ConditionedDevice{Unit: b.want.Unit, Cgroup: b.want.Cgroup, Space: b.want.Space, Names: b.want.Names, Scale: 1}
	old, _ := conditions.Find(conditions.BuiltIn(), "Old phone")
	for round := range 3 {
		if now, err := h.put(t.Context(), b.folder, device, "cond", &old, 1); err != nil || now.Preset == nil {
			t.Fatalf("round %d: on: %v", round, err)
		}
		if now, err := h.put(t.Context(), b.folder, device, "cond", nil, 0); err != nil || now.Preset != nil {
			t.Fatalf("round %d: off: %v", round, err)
		}
	}
	if units.starts != 3 {
		t.Errorf("%d keepers were started for three presets", units.starts)
	}
}

// The request says whose localhost the device has, and the keeper shuts its relay by it, for the next device under the name again.
func TestTheRelayOfAWalledDeviceHasItsWall(t *testing.T) {
	b := newBench(t)
	units := &bookkeeper{keep: func() {}}
	h := &Host{units: units, State: t.TempDir(), Kit: "/kit"}
	slow := conditions.Preset{Name: "slow", Network: &conditions.Network{DelayMS: 1}}
	for _, own := range []bool{true, false} {
		device := &hostfacts.ConditionedDevice{Unit: b.want.Unit, Cgroup: b.want.Cgroup, Space: b.want.Space, Names: b.want.Names, Scale: 1, OwnLocalhost: own}
		ctx, end := context.WithTimeout(t.Context(), 200*time.Millisecond)
		_, _ = h.put(ctx, b.folder, device, "cond", &slow, 1) // nobody answers: the request stays
		end()
		want, err := readDoc[Want](b.folder, wantFile)
		if err != nil || want.OwnLocalhost != own {
			t.Fatalf("asked %v: %+v %v", own, want, err)
		}
		b.keeper.want = want
		if err := b.network(t.Context()); err != nil || (b.relay.machine != nil) != own {
			t.Errorf("a localhost of its own %v: the relay's wall is there %v (%v)", own, b.relay.machine != nil, err)
		}
	}
	b.undo(t.Context())
}

// Another preset for a device that has one: its relay serves meanwhile, and its wall is there the whole time.
func TestAnotherPresetNeverOpensTheRelay(t *testing.T) {
	b := newBench(t)
	b.keeper.want = Want{Unit: b.want.Unit, Cgroup: b.want.Cgroup, Space: b.want.Space, Names: b.want.Names, Scale: 1, OwnLocalhost: true,
		Preset: conditions.Preset{Name: "slow", Network: &conditions.Network{DelayMS: 1}}}
	if err := b.network(t.Context()); err != nil {
		t.Fatal(err)
	}
	done, open := make(chan struct{}), make(chan int)
	go func() {
		n := 0
		for {
			select {
			case <-done:
				open <- n
				return
			default:
				b.relay.mu.Lock()
				if b.relay.machine == nil {
					n++
				}
				b.relay.mu.Unlock()
			}
		}
	}()
	for range 20000 {
		if err := b.network(t.Context()); err != nil {
			t.Fatal(err)
		}
	}
	close(done)
	if n := <-open; n != 0 {
		t.Errorf("the relay had no wall at %d looks", n)
	}
	b.undo(t.Context())
}

func TestARequestWithNoAnswerInTimeMayBeMetYet(t *testing.T) {
	b := newBench(t)
	h := &Host{units: &bookkeeper{keep: func() { <-t.Context().Done() }}, State: t.TempDir(), Kit: "/kit"}
	device := &hostfacts.ConditionedDevice{Unit: b.want.Unit, Cgroup: b.want.Cgroup, Space: b.want.Space, Names: b.want.Names, Scale: 1}
	ctx, end := context.WithTimeout(t.Context(), 200*time.Millisecond)
	defer end()
	if _, err := h.put(ctx, b.folder, device, "cond", &conditions.Preset{Name: "x", Slower: 4}, 1); !errors.Is(err, ports.ErrConditionsUnknown) {
		t.Errorf("%v", err)
	}
}

func TestAKeepersUnitGivesTheDeviceBackHoweverItEnds(t *testing.T) {
	args := (&Host{State: "/state", Kit: "/kit"}).start("/state/conditions/abc", "app.service")
	hook := slices.IndexFunc(args, func(a string) bool { return strings.HasPrefix(a, "--property=ExecStopPost=/") })
	if hook < 0 || !strings.HasSuffix(args[hook], " release /state/conditions/abc") {
		t.Errorf("no stop hook: %q", args)
	}
	for _, want := range []string{"--unit=frostline-conditions-abc.service", "--property=BindsTo=app.service", "--property=MemoryMax=512M", "--slice=app-frostline.slice"} {
		if !slices.Contains(args, want) {
			t.Errorf("no %s in %q", want, args)
		}
	}
	if !slices.Equal(args[len(args)-2:], []string{"keep", "/state/conditions/abc"}) {
		t.Errorf("it does not keep: %q", args)
	}
}

func TestAUnitsStateIsReadFromSystemd(t *testing.T) {
	for shown, want := range map[string]unitState{
		"LoadState=not-found\nActiveState=inactive\n":  gone,
		"LoadState=loaded\nActiveState=active\n":       running,
		"LoadState=loaded\nActiveState=activating\n":   running,
		"LoadState=loaded\nActiveState=deactivating\n": ending,
		"LoadState=loaded\nActiveState=inactive\n":     ending, // its name is taken until systemd forgets it
	} {
		if got := stateIn(shown, nil); got != want {
			t.Errorf("%q is %v, want %v", shown, got, want)
		}
	}
	if stateIn("", errors.New("no systemctl")) != gone {
		t.Error("a box with no manager has a unit")
	}
}

func TestAConnectionToThisMachineIsListed(t *testing.T) {
	at := netip.MustParseAddrPort
	held := []ends{
		{at("127.0.0.1:50001"), at("127.0.0.1:3000")}, // a server on this machine
		{at("127.0.0.1:50002"), at("127.0.0.1:4000")}, // the app's own server, and its end
		{at("127.0.0.1:4000"), at("127.0.0.1:50002")},
		{at("10.0.0.2:50003"), at("203.0.113.9:443")},
		{at("10.0.0.2:50004"), at("8.8.8.8:53")},
		{at("0.0.0.0:5353"), at("0.0.0.0:0")},
	}
	if got, want := leaving(held), []netip.AddrPort{at("127.0.0.1:3000"), at("203.0.113.9:443")}; !slices.Equal(got, want) {
		t.Errorf("%v leave the device, want %v", got, want)
	}
	text, _ := os.ReadFile("/proc/self/cgroup")
	_, path, _ := strings.Cut(strings.TrimSpace(string(text)), "::")
	own := cgroupID("/sys/fs/cgroup" + path)
	if own == 0 {
		t.Skip("no cgroup of this test's own is shown here")
	}
	for _, network := range []string{"tcp4", "tcp6"} {
		l, err := (&net.ListenConfig{}).Listen(t.Context(), network, "localhost:0")
		if err != nil {
			continue // no IPv6 here
		}
		t.Cleanup(func() { _ = l.Close() })
		c, err := (&net.Dialer{}).DialContext(t.Context(), network, l.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = c.Close() })
		want, family := ends{at(c.LocalAddr().String()), at(l.Addr().String())}, uint8(unix.AF_INET)
		if network == "tcp6" {
			family = unix.AF_INET6
		}
		if got := dump(family, unix.IPPROTO_TCP, 1<<1, own); !slices.Contains(got, want) {
			t.Errorf("%s: the kernel's table has no %v", network, want)
		}
	}
}
