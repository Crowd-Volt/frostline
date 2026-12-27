package conditions

import (
	"context"
	"errors"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/cli/arbiter"
	"frostline/domain/conditions"
)

// bench is a keeper on a stand-in device: a DNS daemon, a cgroup folder whose cpu.max the stand-in systemd writes, and listeners
// for the leases.
type bench struct {
	refuse error
	*keeper
	at    string // the device's address
	caps  []float64
	taken []int // ports another forward has
	carry []int // ports the person names
	want  Want
	asked int // leases
}

// again is the keeper that comes after this one ended.
func (b *bench) again() *keeper {
	k := newKeeper(b.folder)
	k.lease, k.setCap = b.lease, b.setCap
	return k
}

func newBench(t *testing.T) *bench {
	t.Helper()
	prefix, lock := prefixWithDaemon(t)
	const space = "dn-0123abcd"
	state := t.TempDir()
	if err := os.MkdirAll(filepath.Join(state, space), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(prefix, filepath.Join(state, space, "p")); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(state, "conditions", "x"), 0o700); err != nil {
		t.Fatal(err)
	}
	const unit = "ios-linux-app-h85-I-20261222T000000Z-abcdef.service"
	cgroup := filepath.Join(t.TempDir(), unit)
	if err := os.Mkdir(cgroup, 0o700); err != nil {
		t.Fatal(err)
	}
	b := &bench{keeper: newKeeper(filepath.Join(state, "conditions", "x")), at: ownAddress()}
	b.want = Want{ID: "1", Unit: unit, Cgroup: cgroup, Space: space, Names: lock}
	b.setCap = func(_ context.Context, _, _ string, percent float64) error {
		b.caps = append(b.caps, percent)
		text := "max 100000"
		if percent > 0 {
			text = "2500 10000"
		}
		return os.WriteFile(filepath.Join(cgroup, "cpu.max"), []byte(text), 0o600)
	}
	b.lease = func(ctx context.Context, _, _ string, port int) (*arbiter.Lease, error) {
		b.asked++
		if b.refuse != nil {
			return nil, b.refuse
		}
		if slices.Contains(b.taken, port) {
			return nil, errors.New("this device already forwards the port")
		}
		at := port
		if port < 1024 {
			at = 0 // not for this account to take
		}
		l, err := (&net.ListenConfig{}).Listen(ctx, "tcp", net.JoinHostPort(b.at, strconv.Itoa(at)))
		if err != nil {
			return nil, err //nolint:wrapcheck // a test's
		}
		t.Cleanup(func() { _ = l.Close() })
		return arbiter.HeldLease(l, b.at, port), nil
	}
	return b
}

func (b *bench) ask(t *testing.T, id, preset string) Now {
	t.Helper()
	b.want.ID, b.want.Off = id, preset == "off"
	b.want.Preset = conditions.Preset{}
	if !b.want.Off {
		p, ok := conditions.Find(conditions.BuiltIn(), preset)
		if !ok {
			t.Fatal(preset)
		}
		b.want.Preset = p
		b.want.Preset.Ports = b.carry
	}
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	b.apply(t.Context())
	now, err := readDoc[Now](b.folder, nowFile)
	if err != nil || now.ID != id {
		t.Fatal(now, err)
	}
	return now
}

func (b *bench) deviceSees(t *testing.T) string {
	t.Helper()
	c := dialDevice(t, b.device())
	_, _ = c.Write(ask(opAddrInfo, 1, false, "api.example.test", 1))
	in := &framed{conn: c}
	if b.names != nil {
		_, _ = in.read(4) // the error word; the stand-in daemon sends none
	}
	_, _, _, addr := readRecord(t, in)
	return addr
}

// toldOffline says that the device carries the mark by which iOS and the core know that there is no network.
func (b *bench) toldOffline() bool {
	st, err := os.Lstat(filepath.Join(b.device(), "var", "run", offlineMark))
	if err != nil {
		return false
	}
	return st.Mode().IsRegular()
}

func TestTheKeeperGoesFromPresetToPresetAndBackToNormal(t *testing.T) {
	b := newBench(t)
	if now := b.ask(t, "1", "3G"); now.Preset == nil || now.Preset.Name != "3G" || now.CPUPercent != 0 || len(b.caps) != 0 {
		t.Errorf("3G: %+v, caps %v", now, b.caps)
	}
	if got := b.deviceSees(t); got != b.at || b.toldOffline() {
		t.Errorf("under 3G a name leads to %q, not the relay; told offline: %v", got, b.toldOffline())
	}
	if now := b.ask(t, "2", "Old phone"); now.CPUPercent != 25 || now.Preset.Name != "Old phone" {
		t.Errorf("Old phone: %+v", now)
	}
	if got := b.deviceSees(t); got != "9.9.9.9" {
		t.Errorf("a preset with no network left names at %q", got)
	}
	if b.ask(t, "3", "Offline"); b.capped {
		t.Error("the CPU cap outlived its preset")
	}
	if got := b.deviceSees(t); got != "" || !b.toldOffline() {
		t.Errorf("offline, a name has the address %q; told offline: %v", got, b.toldOffline())
	}
	if now := b.ask(t, "4", "off"); now.Preset != nil || now.CPUPercent != 0 || b.deviceSees(t) != "9.9.9.9" || b.toldOffline() {
		t.Errorf("off: %+v, told offline: %v", now, b.toldOffline())
	}
	if b.ask(t, "5", "Offline"); !b.toldOffline() {
		t.Error("offline a second time, the device was not told")
	}
	if b.ask(t, "6", "3G"); b.toldOffline() {
		t.Error("from Offline to 3G the device still thinks that it is offline")
	}
}

func TestWhatCannotBeMetLeavesTheDeviceNormalAndSaysWhy(t *testing.T) {
	b := newBench(t)
	b.ask(t, "1", "Old phone")
	b.refuse = errors.New("this account has 8 forwards open")
	now := b.ask(t, "2", "3G")
	if now.Preset != nil || now.Error == "" || now.CPUPercent != 0 || b.deviceSees(t) != "9.9.9.9" {
		t.Errorf("%+v", now)
	}
}

func TestARequestAfterOneThatWasHalfMet(t *testing.T) {
	b := newBench(t)
	b.taken = []int{80} // 443 was had
	if now := b.ask(t, "1", "3G"); now.Preset != nil || !strings.Contains(now.Error, "port 80") {
		t.Errorf("%+v", now)
	}
	b.taken = nil
	if now := b.ask(t, "2", "3G"); now.Preset == nil || !slices.Equal(now.Ports, []int{80, 443}) {
		t.Errorf("%+v", now)
	}
}

func TestAKilledKeeperLeavesNothingBehind(t *testing.T) {
	b := newBench(t)
	b.ask(t, "1", "Old phone")
	b.want.Preset.Network = &conditions.Network{DelayMS: 100}
	b.want.ID = "2"
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	b.apply(t.Context())
	if b.names == nil || capRead(b.want.Cgroup).percent != 25 {
		t.Fatal("nothing was in force")
	}
	if err := markOffline(b.device(), true); err != nil {
		t.Fatal(err)
	}
	b.names.release() // SIGKILL: its descriptors close and nothing else happens
	b.names = nil
	if err := release(t.Context(), b.folder, b.setCap); err != nil {
		t.Fatal(err)
	}
	now, _ := readDoc[Now](b.folder, nowFile)
	if now.Preset != nil || now.Ended == "" || capRead(b.want.Cgroup).percent != 0 || b.deviceSees(t) != "9.9.9.9" || b.toldOffline() {
		t.Errorf("after a killed keeper: %+v, told offline: %v", now, b.toldOffline())
	}
	if err := release(t.Context(), b.folder, b.setCap); err != nil {
		t.Errorf("a second release: %v", err)
	}
}

func TestTheKeeperEndsWithTheDevice(t *testing.T) {
	b := newBench(t)
	b.want.Preset = conditions.Preset{Name: "Slow", Slower: 4}
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- b.run(t.Context()) }()
	b.answered(t, "1")
	b.want.ID, b.want.Preset.Slower = "2", 2 // a second request reaches the running keeper through its folder
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	if now := b.answered(t, "2"); now.Preset == nil || now.Preset.Slower != 2 {
		t.Errorf("%+v", now)
	}
	if err := os.RemoveAll(b.want.Cgroup); err != nil {
		t.Fatal(err)
	}
	select {
	case <-done:
	case <-time.After(20 * time.Second):
		t.Fatal("the keeper outlived the device")
	}
	if now, _ := readDoc[Now](b.folder, nowFile); now.Preset != nil || now.Ended != "the device went down" {
		t.Errorf("%+v", now)
	}
}

func TestTheRelayOutlivesTheAnswersItGave(t *testing.T) {
	if linger < 2*answerTTL*time.Second {
		t.Errorf("the relay lingers %v; an answer lives %d s", linger, answerTTL)
	}
	b := newBench(t)
	b.linger = 1500 * time.Millisecond
	b.want.Preset, _ = conditions.Find(conditions.BuiltIn(), "3G")
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- b.run(t.Context()) }()
	b.answered(t, "1")
	b.want.ID, b.want.Off = "2", true
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	off := time.Now()
	select {
	case <-done:
	case <-time.After(b.linger + 20*time.Second):
		t.Fatal("the keeper never ended")
	}
	if lived := time.Since(off); lived < b.linger {
		t.Errorf("the relay was gone %v after off, want %v", lived, b.linger)
	}
}

// The keeper watches the folder it writes its own answer to: MEASURED 2026-12-22, it woke itself and used a whole CPU.
func TestAnIdleKeeperRests(t *testing.T) {
	b := newBench(t)
	b.want.Preset = conditions.Preset{Name: "Slow", Slower: 4}
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan error, 1)
	go func() { done <- b.run(ctx) }()
	changes, last, began := 0, uint64(0), time.Now()
	for range 150 {
		var st unix.Stat_t
		if unix.Stat(filepath.Join(b.folder, nowFile), &st) == nil && st.Ino != last {
			changes, last = changes+1, st.Ino
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done
	if most := 3 + int(time.Since(began)/tick); changes > most { // the answer, and one look a second
		t.Errorf("an idle keeper wrote %d times, want at most %d", changes, most)
	}
}

func TestTheCapIsTheShareThatGivesSoMuchLessWork(t *testing.T) {
	b := newBench(t)
	b.ask(t, "1", "Old phone")
	b.want.Scale = 2 // the device's clock runs at half speed: half the share does the same work in its time
	b.ask(t, "2", "Old phone")
	if want := []float64{30, 15}; !slices.Equal(b.caps, want) {
		t.Errorf("4x slower is a cap of %v percent of one CPU, want %v", b.caps, want)
	}
}

func TestOffDoesNotWaitForALookupOnItsWay(t *testing.T) {
	b := newBench(t)
	b.want.ID, b.want.Preset = "1", conditions.Preset{Name: "far", Network: &conditions.Network{DelayMS: 10_000}}
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	b.apply(t.Context())
	c := dialDevice(t, b.device())
	_, _ = c.Write(ask(opAddrInfo, 1, false, "api.example.test", 1))
	for began := time.Now(); b.relay.Counts().Lookups == 0 && time.Since(began) < 5*time.Second; {
		time.Sleep(5 * time.Millisecond)
	}
	began := time.Now()
	if b.ask(t, "2", "off"); time.Since(began) > 5*time.Second {
		t.Errorf("off took %v with a lookup on its way", time.Since(began))
	}
}

func TestARecordDoesNotOutliveItsDevice(t *testing.T) {
	b := newBench(t)
	b.ask(t, "1", "3G")
	b.names.release()
	b.names = nil
	if err := os.RemoveAll(b.want.Cgroup); err != nil { // the device and its keeper died together
		t.Fatal(err)
	}
	if err := release(t.Context(), b.folder, b.setCap); err != nil {
		t.Fatal(err)
	}
	if now, err := readDoc[Now](b.folder, nowFile); err != nil || now.Preset != nil || now.Ended != "the device went down" {
		t.Errorf("%+v %v", now, err)
	}
}

func TestOnlyTheDevicesOwnProcessesAreCarried(t *testing.T) {
	text, err := os.ReadFile("/proc/self/cgroup")
	_, path, ok := strings.Cut(strings.TrimSpace(string(text)), "::")
	own := "/sys/fs/cgroup" + path
	if err != nil || !ok || cgroupID(own) == 0 {
		t.Skip("no cgroup of this test's own is shown here")
	}
	for _, c := range []struct {
		cgroup string
		want   bool
	}{{"", false}, {own, true}} {
		b := newBench(t)
		if c.cgroup != "" {
			b.want.Cgroup = c.cgroup
		}
		b.want.Preset = conditions.Preset{Name: "far", Network: &conditions.Network{DelayMS: 1}}
		b.keeper.want = b.want
		b.now.Preset = &b.want.Preset
		if err := b.network(t.Context()); err != nil {
			t.Fatal(err)
		}
		reached := make(chan string, 1)
		b.relay.ask("a.test")
		b.relay.dial = func(_ context.Context, host string, _ int) (net.Conn, error) {
			reached <- host
			return nil, errors.New("far enough")
		}
		port := 21000 + os.Getpid()%9000
		if err := b.openPort(t.Context(), port); err != nil {
			t.Fatal(err)
		}
		if conn, err := (&net.Dialer{}).DialContext(t.Context(), "tcp", net.JoinHostPort(b.at, strconv.Itoa(port))); err == nil {
			_, _ = conn.Write([]byte("GET / HTTP/1.1\r\nHost: a.test\r\n\r\n"))
			_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
			_, _ = conn.Read(make([]byte, 1))
			_ = conn.Close()
		}
		if got := len(reached) == 1; got != c.want {
			t.Errorf("a process of cgroup %q was carried: %v", c.cgroup, got)
		}
		b.dropNetwork()
	}
}

func TestOnlyWhereANameLeadsIsAnsweredHere(t *testing.T) {
	b := newBench(t)
	query := func(rrtype uint32) (code int32, addr string) {
		c := dialDevice(t, b.device())
		_, _ = c.Write(ask(opQuery, 1, false, "_xmpp-client._tcp.example.test", rrtype))
		in := &framed{conn: c}
		if b.relay.Counts().Lookups > 0 || b.now.Preset.Network.Offline {
			_, _ = in.read(4) // the error word; the stand-in daemon sends none
		}
		_, _, code, addr = readRecord(t, in)
		return code, addr
	}
	b.ask(t, "1", "Fast 4G")
	if _, addr := query(33); addr != "9.9.9.9" || b.relay.Counts().Lookups != 0 {
		t.Errorf("an SRV lookup did not reach the daemon: %q", addr)
	}
	b.ask(t, "2", "Offline")
	if code, _ := query(33); code != noSuchRecord {
		t.Errorf("offline, an SRV lookup is answered with %d", code)
	}
}
