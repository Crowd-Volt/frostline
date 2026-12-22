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
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/conditions"
	"frostline/internal/sampler"
)

// ownAddress is a loopback address of this test alone: what the kernel says of other tests' connections is not about it.
func ownAddress(t *testing.T) string {
	t.Helper()
	n := os.Getpid() ^ len(t.Name())<<9
	return netip.AddrFrom4([4]byte{127, 90, byte(n >> 8), byte(n%250 + 1)}).String()
}

// dialAsApps connects as an app's network library does, without waiting (blocking: as the runtime does for Apple's), and says whether the
// connection was taken.
func dialAsApps(t *testing.T, addr string, port int, blocking bool) bool {
	t.Helper()
	fd, err := unix.Socket(unix.AF_INET, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	_ = unix.SetNonblock(fd, !blocking)
	to := &unix.SockaddrInet4{Port: port, Addr: netip.MustParseAddr(addr).As4()}
	if err = unix.Connect(fd, to); errors.Is(err, unix.EINPROGRESS) {
		_, _ = unix.Poll([]unix.PollFd{{Fd: int32(fd), Events: unix.POLLOUT}}, 2000) //nolint:gosec // a descriptor
		code, _ := unix.GetsockoptInt(fd, unix.SOL_SOCKET, unix.SO_ERROR)
		return code == 0
	}
	return err == nil
}

func TestTheKernelSaysThatAConnectionToTheDevicesAddressWasRefused(t *testing.T) {
	addr := ownAddress(t)
	heard, err := hearRefusals(netip.MustParseAddr(addr))
	if err != nil {
		t.Fatal(err)
	}
	defer heard.Close()
	dialAsApps(t, "127.0.0.1", 9, false) // another address
	dialAsApps(t, addr, 8443, false)
	dialAsApps(t, addr, 8443, true)
	var got []int
	for range 2 {
		port, err := heard.next()
		if err != nil {
			t.Fatal(err)
		}
		got = append(got, port)
	}
	if !slices.Equal(got, []int{8443, 0}) { // 0: a connect that waited lost its port before the kernel says it is gone
		t.Errorf("heard %v", got)
	}
}

const requests = `{"seq":1,"kind":"http-origin","origin":"https:\/\/api.example.test:8443"}
{"seq":2,"kind":"http-origin","origin":"https:\/\/www.example.test"}
{"kind":"js-error","message":"http-failure -1004 https:\/\/no.example.test:1"}
{"code":-1004,"kind":"http-failure","url":"https:\/\/api.example.test:9443\/v1?q=1"}
{"code":-1001,"kind":"http-failure","url":"https:\/\/slow.example.test:7443\/"}
{"code":-1004,"kind":"http-failure","url":"https:\/\/192.0.2.7:7000\/"}
{"code":-1004,"kind":"http-failure","url":"https:\/\/red%1b[31m.example.test:7000\/"}
{"code":-1004,"kind":"http-failure","url":"ws:\/\/bad port:x\/"}
`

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

func TestAPortTheAppAlreadyUsesIsOpenBeforeItsFirstRequest(t *testing.T) {
	b := newBench(t)
	b.log(t, requests)
	if now := b.ask(t, "1", "3G"); !slices.Equal(now.Ports, []int{80, 443, 8443}) || len(now.Refused) != 0 {
		t.Errorf("%+v", now)
	}
	b.refuse = errors.New("this account has 8 forwards open")
	b.log(t, `{"kind":"http-origin","origin":"https:\/\/api.example.test:9443"}`+"\n")
	if now := b.ask(t, "2", "Slow 4G"); now.Preset == nil || now.Error != "" { // it may never ask for it again
		t.Errorf("a port that could not be opened ended the preset: %+v", now)
	}
}

// refusedNow waits until the keeper wrote a refusal.
func (b *bench) refusedNow(t *testing.T) []conditions.Refused {
	t.Helper()
	var now Now
	err := sampler.Until(t.Context(), sampler.ConditionsKept, 5*time.Millisecond, func(context.Context) (bool, error) {
		var err error
		now, err = readDoc[Now](b.folder, nowFile)
		return err == nil && len(now.Refused) > 0, nil
	})
	if err != nil {
		t.Fatal(err, now)
	}
	return now.Refused
}

func (b *bench) keep(t *testing.T, preset string) {
	t.Helper()
	p, _ := conditions.Find(conditions.BuiltIn(), preset)
	b.want.ID, b.want.Preset = "1", p
	if err := writeDoc(b.folder, wantFile, b.want); err != nil {
		t.Fatal(err)
	}
	ended := make(chan error, 1)
	ctx, stop := context.WithCancel(t.Context())
	go func() { ended <- b.run(ctx) }()
	t.Cleanup(func() { stop(); <-ended })
	_ = sampler.Until(t.Context(), sampler.ConditionsKept, 5*time.Millisecond, func(context.Context) (bool, error) {
		now, err := readDoc[Now](b.folder, nowFile)
		return err == nil && now.Preset != nil, nil
	})
}

func TestARefusedPortIsNamedAndOpenForTheNextTry(t *testing.T) {
	for _, waits := range []bool{false, true} { // the port from the kernel, and from the app's log
		t.Run(strconv.FormatBool(waits), func(t *testing.T) {
			b := newBench(t)
			b.keep(t, "Fast 4G")
			b.lookUp(t)
			port := 20000 + os.Getpid()%9000
			if dialAsApps(t, b.at, port, waits) {
				t.Fatal("nothing listens there yet")
			}
			if waits {
				b.log(t, `{"code":-1004,"kind":"http-failure","url":"https:\/\/api.example.test:`+strconv.Itoa(port)+`\/"}`+"\n")
			}
			want := conditions.Refused{Host: "api.example.test", Port: port, Times: 1, Carried: true}
			if got := b.refusedNow(t); len(got) != 1 || got[0] != want {
				t.Errorf("refused %+v", got)
			}
			if !dialAsApps(t, b.at, port, waits) {
				t.Error("the second try was refused too")
			}
		})
	}
}

func TestAPortThatCannotBeOpenedSaysWhy(t *testing.T) {
	b := newBench(t)
	b.keep(t, "Fast 4G")
	b.lookUp(t)
	b.mu.Lock()
	b.refuse = errors.New("this account has 8 forwards open, its limit; end one first")
	b.mu.Unlock()
	dialAsApps(t, b.at, 8443, false)
	if got := b.refusedNow(t); len(got) != 1 || got[0].Port != 8443 || got[0].Carried || !strings.Contains(got[0].Why, "8 forwards") {
		t.Errorf("refused %+v", got)
	}
}

func TestARefusalNobodyNamesStillNamesTheHost(t *testing.T) {
	b := newBench(t)
	b.nameWait = 30 * time.Millisecond
	b.keep(t, "Fast 4G")
	b.lookUp(t)
	dialAsApps(t, b.at, 8443, true)
	if got := b.refusedNow(t); len(got) != 1 || got[0].Host != "api.example.test" || got[0].Port != 0 || got[0].Carried {
		t.Errorf("refused %+v", got)
	}
}

func TestAHostileDeviceOpensNoMoreThanTheMostPorts(t *testing.T) {
	b := newBench(t)
	var text strings.Builder
	for port := 7000; port < 7100; port++ {
		text.WriteString(`{"kind":"http-origin","origin":"https:\/\/api.example.test:` + strconv.Itoa(port) + `"}` + "\n")
	}
	b.log(t, text.String())
	if now := b.ask(t, "1", "3G"); len(now.Ports) != maxPorts {
		t.Errorf("%d ports are open: %v", len(now.Ports), now.Ports)
	}
	for port := 7200; port < 7300; port++ {
		b.wasRefused(t.Context(), missed{server: server{"api.example.test", port}})
	}
	if b.look(); len(b.now.Refused) != refusedMax || b.now.Refused[0].Why == "" {
		t.Errorf("%d refusals are kept, the first %+v", len(b.now.Refused), b.now.Refused[0])
	}
}
