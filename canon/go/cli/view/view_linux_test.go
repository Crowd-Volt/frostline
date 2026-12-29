package view

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// liveDir is the repository's live.py, which the kit ships as stack/review/live.
const liveDir = "../../../../review/live"

// childUnits stands in for the user manager: Start runs live.py as a child and returns once it printed its first line,
// which it does after the ready file is written (as systemd-run returns on READY=1).
type childUnits struct {
	t       *testing.T
	cmd     *exec.Cmd
	done    chan struct{}
	started func(*exec.Cmd)
	log     lockedLog // everything the server wrote: what the unit's journal would hold
	starts  int
	mu      sync.Mutex
}

func (u *childUnits) MainPID(context.Context) (int, error) {
	u.mu.Lock()
	defer u.mu.Unlock()
	if u.cmd == nil {
		return 0, nil
	}
	select {
	case <-u.done:
		return 0, nil
	default:
		return u.cmd.Process.Pid, nil
	}
}

func (u *childUnits) Start(ctx context.Context, argv []string) error {
	u.mu.Lock()
	defer u.mu.Unlock()
	if u.cmd != nil {
		select {
		case <-u.done:
		default: // as systemd-run refuses a unit name that is running
			return errors.New("unit " + Unit + " is already running")
		}
	}
	u.starts++
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...) // #nosec G204 -- the verb's own argv in a test
	out, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	var errs bytes.Buffer
	cmd.Stderr = &errs
	if startErr := cmd.Start(); startErr != nil {
		return startErr
	}
	if u.started != nil {
		u.started(cmd)
	}
	line, err := bufio.NewReader(out).ReadString('\n')
	u.log.WriteString(line)
	if err != nil {
		_ = cmd.Wait()
		_, _ = u.log.Write(errs.Bytes())
		return errors.New("the server ended before it was ready: " + errs.String())
	}
	done := make(chan struct{})
	go func() {
		_, _ = io.Copy(&u.log, out)
		_ = cmd.Wait()
		close(done)
	}()
	u.cmd, u.done = cmd, done
	u.t.Cleanup(func() { end(cmd, done) }) // this child, whatever the test did after, failed or not
	return nil
}

// end stops one child and waits for it.
func end(cmd *exec.Cmd, done chan struct{}) {
	_ = cmd.Process.Signal(os.Interrupt)
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		_ = cmd.Process.Kill()
		<-done
	}
}

func (u *childUnits) Stop(context.Context) error {
	u.mu.Lock()
	cmd, done := u.cmd, u.done
	u.mu.Unlock()
	if cmd == nil {
		return nil
	}
	end(cmd, done)
	return nil
}

// lockedLog is a buffer the server's output is copied into while a test reads it.
type lockedLog struct {
	buf bytes.Buffer
	mu  sync.Mutex
}

func (l *lockedLog) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.Write(p)
}

func (l *lockedLog) WriteString(s string) { _, _ = l.Write([]byte(s)) }

func (l *lockedLog) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.buf.String()
}

// account is one Unix account's view: its own kit link, state folder, home and fake CLI that names its own device.
func account(t *testing.T, device string) (*Env, *childUnits) {
	t.Helper()
	root := t.TempDir()
	live, err := filepath.Abs(liveDir)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(filepath.Join(root, "kit", "stack", "review"), 0o750); err != nil {
		t.Fatal(err)
	}
	if err = os.Symlink(live, filepath.Join(root, "kit", "stack", "review", "live")); err != nil {
		t.Fatal(err)
	}
	cli := filepath.Join(root, "frostline")
	script := "#!/bin/sh\necho '{\"devices\": [{\"device\": \"" + device + "\"}]}'\n"
	written := os.WriteFile(cli, []byte(script), 0o700) // #nosec G306 -- a test's fake CLI is run by path
	if written != nil {
		t.Fatal(written)
	}
	units := &childUnits{t: t}
	var children []*exec.Cmd
	units.started = func(cmd *exec.Cmd) { children = append(children, cmd) }
	t.Cleanup(func() { // registered first, so it runs after every child's own stop: no server this test started is left
		for _, cmd := range children {
			if cmd.ProcessState == nil {
				t.Errorf("live.py %d is still running after the test", cmd.Process.Pid)
				_ = cmd.Process.Kill()
			}
		}
	})
	return &Env{Kit: filepath.Join(root, "kit"), CLI: cli, State: filepath.Join(root, "state"), Home: filepath.Join(root, "home"),
		Units: units}, units
}

// devices asks a link's /v1/devices with token, as the page does: the status, and the body.
func devices(t *testing.T, listen, token string) (int, string) {
	t.Helper()
	request, err := http.NewRequestWithContext(context.Background(), http.MethodGet, "http://"+listen+"/v1/devices", http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	request.Header.Set("Authorization", "Bearer "+token)
	reply, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = reply.Body.Close() }()
	body, _ := io.ReadAll(reply.Body)
	return reply.StatusCode, string(body)
}

func tokenOf(t *testing.T, link *Link) string {
	t.Helper()
	_, token, found := strings.Cut(link.URL, "/#t=")
	if !found || len(token) < 24 {
		t.Fatalf("no token in the link's fragment: %d characters after it", len(token))
	}
	return token
}

// TestTwoAccountsOnOneBoxGetTwoWorkingLinks: two members run `frostline view` on one box. Neither meets a taken port: each
// gets its own, each link answers with its own devices, and neither token opens the other's server.
func TestTwoAccountsOnOneBoxGetTwoWorkingLinks(t *testing.T) {
	ctx := context.Background()
	a, _ := account(t, "member-a-device")
	b, _ := account(t, "member-b-device")
	first, err := Run(ctx, &Options{NoScene: true}, a)
	if err != nil {
		t.Fatal(err)
	}
	second, err := Run(ctx, &Options{NoScene: true}, b)
	if err != nil {
		t.Fatal(err)
	}
	if first.Listen == second.Listen {
		t.Fatalf("both accounts on %s", first.Listen)
	}
	for _, link := range []Link{first, second} {
		if host, port, _ := net.SplitHostPort(link.Listen); host != "127.0.0.1" || port == "0" || port == "7447" {
			t.Fatalf("listen %s: want loopback on a port of its own", link.Listen)
		}
	}
	ta, tb := tokenOf(t, &first), tokenOf(t, &second)
	if ta == tb {
		t.Fatal("both accounts have one token")
	}
	if code, body := devices(t, first.Listen, ta); code != 200 || !strings.Contains(body, "member-a-device") || strings.Contains(body, "member-b-device") {
		t.Fatalf("a's link: %d %s", code, body)
	}
	if code, body := devices(t, second.Listen, tb); code != 200 || !strings.Contains(body, "member-b-device") {
		t.Fatalf("b's link: %d %s", code, body)
	}
	if code, _ := devices(t, first.Listen, tb); code != 401 {
		t.Fatalf("b's token on a's server: %d, want 401", code)
	}
	if code, _ := devices(t, second.Listen, ta); code != 401 {
		t.Fatalf("a's token on b's server: %d, want 401", code)
	}
}

// TestARunningServerIsAnsweredAndOneWithOtherOptionsIsReplaced: the verb run again prints the same link without a start;
// asked for other options, it replaces the server.
func TestARunningServerIsAnsweredAndOneWithOtherOptionsIsReplaced(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	first, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	again, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	if again != first || units.starts != 1 {
		t.Fatalf("run again: %+v after %+v, %d starts; want the same link from one start", again, first, units.starts)
	}
	moved, err := Run(ctx, &Options{NoScene: true, Listen: "127.0.0.2:0"}, e)
	if err != nil {
		t.Fatal(err)
	}
	if host, _, _ := net.SplitHostPort(moved.Listen); host != "127.0.0.2" || units.starts != 2 {
		t.Fatalf("asked for 127.0.0.2: %+v after %d starts", moved, units.starts)
	}
}

// TestThePortOfLastTimeIsAskedForAgainAndATakenOneIsLeft: after --stop the account gets its port back; when another
// process took it meanwhile, any free port, not a failure.
func TestThePortOfLastTimeIsAskedForAgainAndATakenOneIsLeft(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	first, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	if err = Stop(ctx, e); err != nil {
		t.Fatal(err)
	}
	back, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	if back.Listen != first.Listen {
		t.Fatalf("after a stop: %s, want the port of last time %s", back.Listen, first.Listen)
	}
	if err = Stop(ctx, e); err != nil {
		t.Fatal(err)
	}
	var lc net.ListenConfig
	squatter, err := lc.Listen(ctx, "tcp", first.Listen)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = squatter.Close() }()
	moved, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatalf("the port of last time taken: %v, want another port", err)
	}
	if moved.Listen == first.Listen || units.starts != 3 {
		t.Fatalf("the port of last time taken: %+v after %d starts", moved, units.starts)
	}
}

// TestAnAskedPortThatIsTakenFailsAndShowsNoLink: the link is shown only for a port this server holds.
func TestAnAskedPortThatIsTakenFailsAndShowsNoLink(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	var lc net.ListenConfig
	squatter, err := lc.Listen(ctx, "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = squatter.Close() }()
	link, err := Run(ctx, &Options{NoScene: true, Listen: squatter.Addr().String()}, e)
	if err == nil || link.URL != "" {
		t.Fatalf("a taken port asked for: %+v, %v; want an error and no link", link, err)
	}
	if !strings.Contains(units.log.String(), "Address already in use") {
		t.Fatalf("the server's log: %s", units.log.String())
	}
}

// TestNoLogOrJournalLineHoldsTheToken: the link with its token goes to the person's terminal only. Everything the server
// wrote over a run (what its unit's journal holds) names the token's file, never the token.
func TestNoLogOrJournalLineHoldsTheToken(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	link, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	token := tokenOf(t, &link)
	if code, _ := devices(t, link.Listen, token); code != 200 {
		t.Fatalf("the link: %d", code)
	}
	if code, _ := devices(t, link.Listen, strings.Repeat("x", 32)); code != 401 {
		t.Fatalf("another token: %d", code)
	}
	if err = Stop(ctx, e); err != nil {
		t.Fatal(err)
	}
	log := units.log.String()
	if !strings.Contains(log, "Frostline canvas on http://"+link.Listen+"/") {
		t.Fatalf("the log has no start line: %q", log)
	}
	if strings.Contains(log, token) {
		t.Fatal("the server's log holds the token")
	}
}

// TestANewTokenEndsTheOldLink: --new-token replaces the server and its token; the old link opens nothing.
func TestANewTokenEndsTheOldLink(t *testing.T) {
	ctx := context.Background()
	e, _ := account(t, "d1")
	old, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	renewed, err := Run(ctx, &Options{NoScene: true, NewToken: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	if tokenOf(t, &renewed) == tokenOf(t, &old) {
		t.Fatal("--new-token kept the token")
	}
	if code, _ := devices(t, renewed.Listen, tokenOf(t, &old)); code != 401 {
		t.Fatalf("the old token after --new-token: %d", code)
	}
}

// TestAReadyFileOfAnotherProcessIsNoRunningServer: a ready file left by a server that ended, or written by anything but the
// unit's main process, never yields a link to whatever holds that port now.
func TestAReadyFileOfAnotherProcessIsNoRunningServer(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	if _, err := Run(ctx, &Options{NoScene: true}, e); err != nil {
		t.Fatal(err)
	}
	pid, _ := units.MainPID(ctx)
	forged := `{"pid": ` + strconv.Itoa(pid+1) + `, "listen": "127.0.0.1:1", "scene": false}`
	if err := os.WriteFile(e.ready(), []byte(forged), 0o600); err != nil {
		t.Fatal(err)
	}
	link, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	if link.Listen == "127.0.0.1:1" || units.starts != 2 {
		t.Fatalf("a forged ready file: %+v after %d starts", link, units.starts)
	}
}

// TestDrawnIsTheServersOwnOption: a server that shows pictures is not the one asked for with --drawn, nor the other way round,
// and only --drawn starts it so.
func TestDrawnIsTheServersOwnOption(t *testing.T) {
	for _, drawn := range []bool{false, true} {
		for _, runs := range []bool{false, true} {
			if got := fits(&Options{Drawn: drawn}, true, &ready{Listen: "127.0.0.1:9", Scene: true, Drawn: runs}); got != (drawn == runs) {
				t.Errorf("asked %v, runs %v: fits %v", drawn, runs, got)
			}
		}
		if got := slices.Contains((&Env{}).argv("127.0.0.1:0", true, drawn), "--drawn"); got != drawn {
			t.Errorf("asked %v: started with --drawn %v", drawn, got)
		}
	}
}

// TestTheWordsAreRead: the options, and what is refused.
// An agent that hands the link over at its end changes nothing of a page that somebody has open, and a page that was asked to
// listen elsewhere stays there: the link on somebody's phone goes on leading to it.
func TestThePageThatRunsIsKept(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	first, err := Run(ctx, &Options{NoScene: true, Listen: "127.0.0.2:0"}, e)
	if err != nil {
		t.Fatal(err)
	}
	for _, o := range []Options{{Keep: true}, {NoScene: true}} {
		got, runErr := Run(ctx, &o, e)
		if runErr != nil || got != first || units.starts != 1 {
			t.Fatalf("%+v: %+v %v after %d starts, want %+v from the one start", o, got, runErr, units.starts, first)
		}
	}
	if err = Stop(ctx, e); err != nil {
		t.Fatal(err)
	}
	e.Kit = t.TempDir() // started anew it would need its kit: without one it says so, and gives no link
	if _, err = Run(ctx, &Options{Keep: true}, e); err == nil || units.starts != 1 {
		t.Fatalf("no page and no kit: %v after %d starts", err, units.starts)
	}
}

func TestTheLinkOpensOnItsDeviceAndNamesAWiderOne(t *testing.T) {
	ctx := context.Background()
	e, _ := account(t, "d1")
	plain, err := Run(ctx, &Options{NoScene: true}, e)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(plain.URL, "&d=") || plain.Reach != ReachHere || plain.Wider != "" {
		t.Fatalf("no device named, no tailnet: %+v", plain)
	}
	e.Tailnet = func() string { return "100.64.0.9" }
	named, err := Run(ctx, &Options{NoScene: true, Device: "d1"}, e)
	if err != nil {
		t.Fatal(err)
	}
	if named.URL != plain.URL+"&d=d1" || named.Wider != "frostline view --listen 100.64.0.9:0" || !strings.HasSuffix(named.Said, named.Wider) {
		t.Fatalf("a device and a tailnet: %+v", named)
	}
	data, err := json.Marshal(named.Answer())
	if err != nil || !strings.Contains(string(data), `"wider":"frostline view --listen 100.64.0.9:0"`) || !strings.Contains(string(data), `"reach":"this-machine"`) {
		t.Fatalf("%v %s", err, data)
	}
}

func TestTheWordsAreRead(t *testing.T) {
	for _, c := range []struct {
		words   []string
		problem string
		want    Options
	}{
		{nil, "", Options{}},
		{[]string{"--listen", "100.64.0.1:7447", "--no-scene"}, "", Options{Listen: "100.64.0.1:7447", NoScene: true}},
		{[]string{"--listen=127.0.0.1:0", "--new-token"}, "", Options{Listen: "127.0.0.1:0", NewToken: true}},
		{[]string{"--stop"}, "", Options{Stop: true}},
		{[]string{"--drawn"}, "", Options{Drawn: true}},
		{[]string{"--drawn", "--no-scene"}, "give one of them", Options{}},
		{[]string{"--stop", "--drawn"}, "--stop takes no other option", Options{}},
		{[]string{"--keep"}, "", Options{Keep: true}},
		{[]string{"--keep", "--drawn"}, "--keep leaves the page as it runs", Options{}},
		{[]string{"--listen", "127.0.0.2:0", "--keep"}, "--keep leaves the page as it runs", Options{}},
		{[]string{"--stop", "--keep"}, "--stop takes no other option", Options{}},
		{[]string{"--stop", "--no-scene"}, "--stop takes no other option", Options{}},
		{[]string{"--listen", "box:7447"}, "--listen takes an address", Options{}},
		{[]string{"--listen", "127.0.0.2:0"}, "", Options{Listen: "127.0.0.2:0"}},
		{[]string{"--listen", "100.127.255.254:7447"}, "", Options{Listen: "100.127.255.254:7447"}},
		{[]string{"--listen", "10.0.0.1:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "172.16.0.1:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "192.168.1.1:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "100.128.0.1:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "8.8.8.8:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "0.0.0.0:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "[::1]:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen", "[::ffff:127.0.0.1]:7447"}, "loopback or tailnet", Options{}},
		{[]string{"--listen"}, "view takes", Options{}},
		{[]string{"--far", "box"}, "view takes", Options{}},
	} {
		got, problem := ParseArgs(c.words)
		if c.problem != "" {
			if !strings.Contains(problem, c.problem) {
				t.Errorf("%q: problem %q, want %q", c.words, problem, c.problem)
			}
			continue
		}
		if problem != "" || got != c.want {
			t.Errorf("%q: %+v %q, want %+v", c.words, got, problem, c.want)
		}
	}
}

// TestAKitWithoutTheViewOrItsCanvasKitIsRefused: nothing starts.
func TestAKitWithoutTheViewOrItsCanvasKitIsRefused(t *testing.T) {
	ctx := context.Background()
	e, units := account(t, "d1")
	var refusal *Refusal
	if _, err := Run(ctx, &Options{}, e); !errors.As(err, &refusal) || !strings.Contains(refusal.Message, "CanvasKit") {
		t.Fatalf("no CanvasKit: %v", err)
	}
	e.Kit = t.TempDir()
	if _, err := Run(ctx, &Options{NoScene: true}, e); !errors.As(err, &refusal) || refusal.Next.Said("").Next != "frostline update" ||
		refusal.Next.Said("").Hint != "a person decides this" {
		t.Fatalf("no live.py: %v", err)
	}
	if units.starts != 0 {
		t.Fatalf("%d starts", units.starts)
	}
}

// pinnedUnits is a unit whose main process is pid, as the user manager would say; it starts nothing.
type pinnedUnits struct{ pid int }

func (u pinnedUnits) MainPID(context.Context) (int, error) { return u.pid, nil }
func (pinnedUnits) Start(context.Context, []string) error  { return errors.New("no start in this test") }
func (pinnedUnits) Stop(context.Context) error             { return nil }

// squatted is an account whose unit's main process is pid and whose ready file names listen: what the verb finds when the
// port the ready file names is held by whatever holds it now.
func squatted(t *testing.T, pid int, listen string) *Env {
	t.Helper()
	e, _ := account(t, "d1")
	e.Units = pinnedUnits{pid: pid}
	for _, folder := range []string{e.folder(), filepath.Dir(e.TokenFile())} {
		if err := os.MkdirAll(folder, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	ready := `{"pid": ` + strconv.Itoa(pid) + `, "listen": "` + listen + `", "scene": false}`
	if err := os.WriteFile(e.ready(), []byte(ready), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(e.TokenFile(), []byte(strings.Repeat("s", 43)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return e
}

// TestALinkIsShownOnlyForAPortTheUnitsOwnProcessHolds: on a shared box another member's process can listen on this
// account's port while its server is down. The verb then refuses, and its refusal holds no token; the same ready file
// with the port held by the unit's own process gives the link.
func TestALinkIsShownOnlyForAPortTheUnitsOwnProcessHolds(t *testing.T) {
	ctx := context.Background()
	var lc net.ListenConfig
	squatter, err := lc.Listen(ctx, "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = squatter.Close() }()
	unit := exec.CommandContext(ctx, "/bin/sleep", "60") // the unit's main process: alive, holding no port
	if err = unit.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = unit.Process.Kill(); _ = unit.Wait() }) // this child, by its own handle
	e := squatted(t, unit.Process.Pid, squatter.Addr().String())
	link, err := Run(ctx, &Options{NoScene: true}, e)
	var refusal *Refusal
	if !errors.As(err, &refusal) || link.URL != "" || !strings.Contains(refusal.Message, "another process") {
		t.Fatalf("a port held by another process: a link on %q, %v; want a refusal and no link", link.Listen, err)
	}
	if strings.Contains(refusal.Message+strings.Join(refusal.Next.Said("").Lines(), " "), strings.Repeat("s", 24)) {
		t.Fatal("the refusal holds the token")
	}
	held := squatted(t, os.Getpid(), squatter.Addr().String()) // this test's process holds the listener
	if link, err = Run(ctx, &Options{NoScene: true}, held); err != nil || !strings.HasPrefix(link.URL, "http://"+squatter.Addr().String()+"/#t=") {
		t.Fatalf("the unit's own process holds the port: %v", err)
	}
	if _, err = Run(ctx, &Options{NoScene: true}, squatted(t, os.Getpid(), "127.0.0.1:1")); err == nil {
		t.Fatal("a port nothing listens on gave a link")
	}
}

// kernelRow is one line of /proc/net/tcp as the kernel writes it: the address as words in this machine's byte order.
func kernelRow(ip net.IP, port, state string, uid int, inode string) string {
	return row(ip.To4(), port, state, uid, inode)
}

// kernelRow6 is one line of /proc/net/tcp6: sixteen bytes of address, in the same words.
func kernelRow6(ip net.IP, port, state string, uid int, inode string) string {
	return row(ip.To16(), port, state, uid, inode)
}

func row(raw net.IP, port, state string, uid int, inode string) string {
	word := make([]byte, len(raw))
	for i := 0; i < len(raw); i += 4 {
		binary.NativeEndian.PutUint32(word[i:], binary.BigEndian.Uint32(raw[i:]))
	}
	return fmt.Sprintf("   0: %X:%s 00000000:0000 %s 00000000:00000000 00:00000000 00000000 %5d        0 %s 1 0 100 0 0 10 0",
		word, port, state, uid, inode)
}

// TestTheHolderIsReadFromTheKernelsTables: heldBy against tables written as the kernel writes them.
func TestTheHolderIsReadFromTheKernelsTables(t *testing.T) {
	const pid, uid = 4242, 1000
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, "net"), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, strconv.Itoa(pid), "fd"), 0o750); err != nil {
		t.Fatal(err)
	}
	for fd, target := range map[string]string{"3": "socket:[111]", "4": "/dev/null", "5": "pipe:[222]"} {
		if err := os.Symlink(target, filepath.Join(root, strconv.Itoa(pid), "fd", fd)); err != nil {
			t.Fatal(err)
		}
	}
	head := "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
	tables := func(tcp, tcp6 []string) {
		for name, rows := range map[string][]string{"tcp": tcp, "tcp6": tcp6} {
			if err := os.WriteFile(filepath.Join(root, "net", name), []byte(head+strings.Join(rows, "\n")+"\n"), 0o600); err != nil {
				t.Fatal(err)
			}
		}
	}
	loop := net.IPv4(127, 0, 0, 1)
	for _, c := range []struct {
		what      string
		problem   string
		tcp, tcp6 []string
	}{
		{"its own listener", "", []string{kernelRow(loop, "1D17", "0A", uid, "111")}, nil},
		{"another account's", "another account (uid 1001)", []string{kernelRow(loop, "1D17", "0A", 1001, "111")}, nil},
		{"another process's", "another process", []string{kernelRow(loop, "1D17", "0A", uid, "333")}, nil},
		{"nothing listens", "nothing listens", []string{kernelRow(loop, "1D17", "01", uid, "333")}, nil},
		{"another port", "nothing listens", []string{kernelRow(loop, "1D18", "0A", 1001, "333")}, nil},
		{"another address", "", []string{kernelRow(net.IPv4(127, 0, 0, 2), "1D17", "0A", 1001, "333"), kernelRow(loop, "1D17", "0A", uid, "111")}, nil},
		{"a wildcard of another's", "another account", []string{kernelRow(loop, "1D17", "0A", uid, "111"), kernelRow(net.IPv4zero, "1D17", "0A", 1001, "333")}, nil},
		{"IPv6 any of another's", "another account", []string{kernelRow(loop, "1D17", "0A", uid, "111")}, []string{kernelRow6(net.IPv6unspecified, "1D17", "0A", 1001, "333")}},
		{"mapped IPv4 of another's", "another account", nil, []string{kernelRow6(net.ParseIP("::ffff:127.0.0.1"), "1D17", "0A", 1001, "333")}},
		{"IPv6 loopback of another's", "", []string{kernelRow(loop, "1D17", "0A", uid, "111")}, []string{kernelRow6(net.IPv6loopback, "1D17", "0A", 1001, "333")}},
	} {
		tables(c.tcp, c.tcp6)
		err := heldBy(root, "127.0.0.1:7447", pid, uid)
		if c.problem == "" && err != nil || c.problem != "" && (err == nil || !strings.Contains(err.Error(), c.problem)) {
			t.Errorf("%s: %v, want %q", c.what, err, c.problem)
		}
	}
	tables([]string{kernelRow(loop, "1D17", "0A", uid, "111")}, nil)
	if err := heldBy(root, "127.0.0.1:7447", pid+1, uid); err == nil {
		t.Error("a process whose open files cannot be read holds nothing")
	}
	if err := heldBy(root, "localhost:7447", pid, uid); err == nil {
		t.Error("a name, not an address")
	}
}
