package conditions

import (
	"context"
	"errors"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/domain/conditions"
	"frostline/internal/sampler"
)

var addresses atomic.Uint32 //nolint:gochecknoglobals // a counter

// ownAddress is a loopback address of one stand-in device alone, outside the range the box guards for real ones.
func ownAddress() string {
	n := uint32(os.Getpid())*64 + addresses.Add(1) //nolint:gosec // any number will do
	return netip.AddrFrom4([4]byte{127, byte(50 + n>>16%40), byte(n >> 8), byte(n%250 + 1)}).String()
}

const requests = `{"seq":1,"kind":"http-origin","origin":"https:\/\/api.example.test:8443"}
{"seq":2,"kind":"http-origin","origin":"https:\/\/www.example.test"}
{"kind":"js-error","message":"http-failure -1004 https:\/\/no.example.test:1"}
{"code":-1004,"kind":"http-failure","url":"https:\/\/api.example.test:9443\/v1?q=1"}
{"code":-1001,"kind":"http-failure","url":"https:\/\/slow.example.test:7443\/"}
{"code":-1004,"kind":"http-failure","url":"https:\/\/192.0.2.7:7000\/"}
{"code":-1004,"kind":"http-failure","url":"http:\/\/localhost:7000\/"}
{"code":-1004,"kind":"http-failure","url":"https:\/\/red%1b[31m.example.test:7000\/"}
{"code":-1004,"kind":"http-failure","url":"ws:\/\/bad port:x\/"}
`

func origin(port int) string {
	return `{"kind":"http-origin","origin":"https:\/\/api.example.test:` + strconv.Itoa(port) + `"}` + "\n"
}

func failure(port int) string {
	return `{"code":-1004,"kind":"http-failure","url":"https:\/\/api.example.test:` + strconv.Itoa(port) + `\/v1"}` + "\n"
}

func TestTheAppsLogNamesTheServersItReachedAndTheOnesItCouldNot(t *testing.T) {
	reached, missed := serversIn([]byte(requests))
	if want := []server{{"api.example.test", 8443}, {"www.example.test", 443}}; !slices.Equal(reached, want) {
		t.Errorf("reached %v", reached)
	}
	if want := []server{{"api.example.test", 9443}}; !slices.Equal(missed, want) {
		t.Errorf("missed %v", missed)
	}
}

func (b *bench) log(t *testing.T, text string) {
	t.Helper()
	frames := filepath.Join(deviceFolder(b.folder, b.want.Space), "frames")
	if err := os.MkdirAll(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	f, err := os.OpenFile(filepath.Join(frames, consoleLog), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600) // #nosec G304 -- a test's own folder
	if err == nil {
		_, err = f.WriteString(text)
		err = errors.Join(err, f.Close())
	}
	if err != nil {
		t.Fatal(err)
	}
}

// ticks is what the keeper does each second.
func (b *bench) ticks() Now {
	b.nameRefused(context.Background())
	b.look()
	return b.now
}

func TestAPortTheAppAlreadyUsesIsCarriedAtItsFirstRequest(t *testing.T) {
	b := newBench(t)
	b.log(t, requests+origin(3000))
	b.taken = []int{3000} // by a forward: it does not hide the other
	if now := b.ask(t, "1", "3G"); !slices.Equal(now.Ports, []int{80, 443, 8443}) || len(now.Refused) != 0 {
		t.Errorf("%+v", now)
	}
}

func TestAPersonsPortsComeFirstAndAreMetWhole(t *testing.T) {
	b := newBench(t)
	b.log(t, origin(7001)+origin(7002)+origin(7003))
	b.carry = []int{8443, 9000}
	if now := b.ask(t, "1", "3G"); !slices.Equal(now.Ports, []int{80, 443, 7002, 7003, 8443, 9000}) { // the last used ones fill the rest
		t.Errorf("%+v", now)
	}
	b = newBench(t)
	b.carry, b.taken = []int{8443, 9000}, []int{9000}
	if now := b.ask(t, "1", "3G"); now.Preset != nil || !strings.Contains(now.Error, "port 9000") {
		t.Errorf("a port the person named is missing, and nothing says so: %+v", now)
	}
}

// What an app writes or does under a preset opens nothing; the answer names it, once for each time it happened.
func TestARefusedPortIsNamedAndNotOpened(t *testing.T) {
	b := newBench(t)
	b.log(t, failure(5000)) // of before: these conditions did not refuse it
	b.ask(t, "1", "Fast 4G")
	asked := b.asked
	b.log(t, failure(8443)+origin(7000)+failure(443)+failure(8443))
	want := []conditions.Refused{{Host: "api.example.test", Port: 8443, Times: 2, Why: "these conditions do not carry port 8443"}}
	for range 3 {
		if now := b.ticks(); !slices.Equal(now.Refused, want) || !slices.Equal(now.Ports, []int{80, 443}) {
			t.Errorf("%+v", now)
		}
	}
	if b.asked != asked {
		t.Errorf("the app had %d leases asked for", b.asked-asked)
	}
	b.carry = []int{8443} // what the answer says to do
	if now := b.ask(t, "2", "Fast 4G"); len(now.Refused) != 0 || !slices.Equal(now.Ports, []int{80, 443, 8443}) {
		t.Errorf("%+v", now)
	}
}

func TestNothingIsNamedOrOpenedOfflineOrAfterOff(t *testing.T) {
	b := newBench(t)
	b.log(t, origin(7000))
	if now := b.ask(t, "1", "Offline"); !slices.Equal(now.Ports, []int{80, 443}) {
		t.Errorf("offline: %+v", now)
	}
	b.log(t, failure(8443))
	if now := b.ticks(); len(now.Refused) != 0 {
		t.Errorf("offline refuses everything, not a port: %+v", now)
	}
	if now := b.ask(t, "2", "3G"); len(now.Refused) != 0 { // the failures of offline are not this preset's
		t.Errorf("3G: %+v", now)
	}
	b.ask(t, "3", "off")
	asked := b.asked
	b.log(t, origin(7100)+failure(7200))
	if now := b.ticks(); len(now.Refused) != 0 || b.asked != asked {
		t.Errorf("after off: %+v, %d leases asked for", now, b.asked-asked)
	}
}

func TestAnAppsLogAsksForAFewLeasesAtMost(t *testing.T) {
	b := newBench(t)
	var text strings.Builder
	for port := 7000; port < 7100; port++ {
		text.WriteString(origin(port))
	}
	b.log(t, text.String())
	if now := b.ask(t, "1", "3G"); len(now.Ports) != maxPorts {
		t.Errorf("%d ports are open: %v", len(now.Ports), now.Ports)
	}
	b = newBench(t)
	b.log(t, text.String())
	for port := 7000; port < 7100; port++ {
		b.taken = append(b.taken, port)
	}
	if b.ask(t, "1", "3G"); b.asked > 2+2*conditions.MaxPorts {
		t.Errorf("one request asked for %d leases", b.asked)
	}
	for port := 7200; port < 7300; port++ {
		b.log(t, failure(port))
	}
	if now := b.ticks(); len(now.Refused) != refusedMax {
		t.Errorf("%d refusals are kept", len(now.Refused))
	}
}

// A lease goes back when its process ends, so a keeper whose ports leave no room for the ones named now makes way for the next one.
func TestAKeeperWithoutRoomForANamedPortMakesWay(t *testing.T) {
	b := newBench(t)
	b.log(t, origin(7001)+origin(7002)+origin(7003)+origin(7004))
	b.want.ID, b.want.Preset = "1", conditions.Preset{Name: "x", Network: &conditions.Network{DelayMS: 1}}
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	ended := make(chan error, 1)
	go func() { ended <- b.run(t.Context()) }()
	b.answered(t, "1")
	b.want.ID, b.want.Preset.Ports = "2", []int{8443}
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	select {
	case <-ended:
	case <-time.After(20 * time.Second):
		t.Fatal("the keeper stays")
	}
	next := b.again()
	next.apply(t.Context())
	defer next.dropNetwork()
	if now := next.now; !slices.Equal(now.Ports, []int{80, 443, 7002, 7003, 7004, 8443}) {
		t.Errorf("%+v", now)
	}
}

// answered waits for the keeper's answer to a request.
func (b *bench) answered(t *testing.T, id string) Now {
	t.Helper()
	var now Now
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	err := sampler.Until(ctx, sampler.ConditionsKept, 5*time.Millisecond, func(context.Context) (bool, error) {
		got, err := readDoc[Now](b.folder, nowFile)
		now = got
		return err == nil && got.ID == id, nil
	})
	if err != nil {
		t.Fatalf("request %s was not answered: %v", id, err)
	}
	return now
}
