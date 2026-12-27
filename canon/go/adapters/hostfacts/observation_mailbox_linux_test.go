package hostfacts_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"frostline/adapters/ax"
	"frostline/adapters/guest"
	"frostline/adapters/hostfacts"
	"frostline/domain/observe"
)

type sequence struct {
	mu sync.Mutex
	n  int
}

func (s *sequence) Hold(context.Context) (func(), error) { s.mu.Lock(); return s.mu.Unlock, nil }
func (s *sequence) Counter() (int, error)                { return max(s.n, 1), nil }
func (s *sequence) SetCounter(n int) error               { s.n = n; return nil }

func newMailbox(t *testing.T) (*ax.Mailbox, string) {
	t.Helper()
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	anchor, err := os.Open(root) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = anchor.Close() })
	dir, err := guest.Open(context.Background(), anchor, "frames", uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = dir.Close() })
	// The fake observer is a goroutine of this process: it gets as long as it needs (12-09: PlaceFailed under -race at load ~360).
	return &ax.Mailbox{Dir: dir, Seq: &sequence{}, Alive: func(pid int) bool { return pid == os.Getpid() }, Hosted: 30 * time.Second},
		filepath.Join(root, "frames")
}

// observer answers command files in folder the way the in-app observer does: claim (.taken), mark the start, write the result
// whole. answer maps a command's verb and argument to its reply; "" leaves the command unanswered.
func observer(t *testing.T, folder, prefix string, answer func(verb, argument string) string) func() {
	t.Helper()
	stop := make(chan struct{})
	done := make(chan struct{})
	go func() {
		defer close(done)
		seen := map[string]bool{}
		for {
			select {
			case <-stop:
				return
			case <-time.After(2 * time.Millisecond):
			}
			names, _ := filepath.Glob(filepath.Join(folder, prefix+"*.txt"))
			for _, name := range names {
				if seen[name] {
					continue
				}
				seen[name] = true
				body, _ := os.ReadFile(name) //nolint:gosec // a test folder
				verb, argument, _ := strings.Cut(string(body), "\n")
				reply := answer(verb, argument)
				if reply == "" {
					continue
				}
				result := strings.Replace(strings.TrimSuffix(name, ".txt"), "-cmd-", "-result-", 1) + ".json"
				_ = os.WriteFile(result+".tmp", []byte(reply), 0o600)
				_ = os.Rename(result+".tmp", result)
			}
		}
	}()
	return func() { close(stop); <-done }
}

func TestCommandNumbersThroughTheCounterAndReturnsTheAnswer(t *testing.T) {
	mailbox, folder := newMailbox(t)
	defer observer(t, folder, "frostline-text-cmd-", func(verb, argument string) string {
		return fmt.Sprintf(`{"status":"ok","echo":%q}`, verb+"/"+argument)
	})()
	for want := 1; want <= 3; want++ {
		reply, err := mailbox.Command(context.Background(), "hitnodes", "1,2", time.Second)
		if err != nil {
			t.Fatal(err)
		}
		if string(reply) != `{"status":"ok","echo":"hitnodes/1,2"}` {
			t.Fatalf("reply %s", reply)
		}
		if _, err := os.Stat(filepath.Join(folder, "frostline-text-cmd-"+strconv.Itoa(want)+".txt")); err != nil {
			t.Fatalf("command %d not numbered in order: %v", want, err)
		}
	}
}

func TestCommandSkipsANameTheGuestTook(t *testing.T) {
	mailbox, folder := newMailbox(t)
	if err := os.WriteFile(filepath.Join(folder, "frostline-text-result-1.json"), []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}
	defer observer(t, folder, "frostline-text-cmd-", func(string, string) string { return `{"status":"ok"}` })()
	if _, err := mailbox.Command(context.Background(), "tree", "", time.Second); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(folder, "frostline-text-cmd-2.txt")); err != nil {
		t.Fatalf("a taken number must be skipped: %v", err)
	}
}

func TestCommandWaitsForAWholeAnswer(t *testing.T) {
	mailbox, folder := newMailbox(t)
	go func() { // a result written in place, in two writes
		// only once the command is published: a result already there takes number 1, and the command becomes 2
		// (TestCommandSkipsANameTheGuestTook). A fixed 20 ms let a starved Command publish late: a stall on command 2 (12-11).
		for range 30000 { // 30 s bounds a hang only
			if _, err := os.Stat(filepath.Join(folder, "frostline-text-cmd-1.txt")); err == nil {
				break
			}
			time.Sleep(time.Millisecond)
		}
		file, _ := os.Create(filepath.Join(folder, "frostline-text-result-1.json")) //nolint:gosec // a test folder
		// a reader sees the first half at once, with no fsync (one took up to 209 ms beside a -race -p=8 run at load 36 on 8 CPUs)
		_, _ = file.WriteString(`{"status":`)
		time.Sleep(30 * time.Millisecond)
		_, _ = file.WriteString(`"ok"}`)
		_ = file.Close()
	}()
	// The writer is a goroutine of this test: like the fake observer (newMailbox), it gets as long as it needs, and the wait bounds a
	// hang only. A pass returns at the whole answer. 2 s was a budget for this process's own goroutine, and under -race -p=8 it ran
	// out before the writer was done (12-11, #2427's check: "did not pick it up in 2s").
	reply, err := mailbox.Command(context.Background(), "tree", "", 30*time.Second)
	if err != nil || string(reply) != `{"status":"ok"}` {
		t.Fatalf("%s %v", reply, err)
	}
}

func TestCommandStallSaysWhichSideStopped(t *testing.T) {
	cases := []struct {
		setup func(folder string)
		state string
	}{
		{func(string) {}, "no-pickup"},
		{func(folder string) { _ = os.WriteFile(filepath.Join(folder, "frostline-text-cmd-1.taken"), nil, 0o600) }, "queued"},
		{func(folder string) {
			_ = os.WriteFile(filepath.Join(folder, "frostline-text-cmd-1.taken"), nil, 0o600)
			_ = os.WriteFile(filepath.Join(folder, "frostline-text-cmd-1.started"), []byte(`{"queued_ms":3300}`), 0o600)
		}, "walking"},
	}
	for _, c := range cases {
		t.Run(c.state, func(t *testing.T) {
			mailbox, folder := newMailbox(t)
			go func() { time.Sleep(10 * time.Millisecond); c.setup(folder) }()
			// the wait leaves the 10 ms setup room on a loaded check pool (150 ms let it land late: a queued case read as no-pickup)
			_, err := mailbox.Command(context.Background(), "tree", "", 800*time.Millisecond)
			var stall *ax.StallError
			if !errors.As(err, &stall) || stall.State != c.state || stall.N != 1 || stall.Verb != "tree" {
				t.Fatalf("want a %s stall, got %#v (%v)", c.state, stall, err)
			}
			if c.state == "walking" && (stall.QueuedMS == nil || *stall.QueuedMS != 3300) {
				t.Fatalf("queued_ms not carried: %+v", stall)
			}
			if !strings.HasPrefix(err.Error(), "no observer result for text command 1 (tree): ") {
				t.Fatalf("words: %v", err)
			}
		})
	}
}

func TestCommandEndsWithItsContextNotAStall(t *testing.T) {
	mailbox, _ := newMailbox(t)
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	_, err := mailbox.Command(ctx, "tree", "", time.Minute)
	var stall *ax.StallError
	if errors.As(err, &stall) || !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("a done context is not a stall: %v", err)
	}
}

func TestHostedProcessesAndCommands(t *testing.T) {
	mailbox, folder := newMailbox(t)
	pid := os.Getpid()
	ready := filepath.Join(folder, fmt.Sprintf("frostline-hosted-%d.ready", pid))
	if err := os.WriteFile(ready, []byte("/usr/libexec/kbd\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	// a dead process's announcement and noise are not listed
	_ = os.WriteFile(filepath.Join(folder, "frostline-hosted-2147483646.ready"), []byte("/x/ghost"), 0o600)
	_ = os.WriteFile(filepath.Join(folder, "frostline-hosted-abc.ready"), []byte("/x/bad"), 0o600)
	procs, err := mailbox.HostedProcesses(context.Background())
	if err != nil || len(procs) != 1 || procs[0].PID != pid || procs[0].Process != "kbd" {
		t.Fatalf("%+v %v", procs, err)
	}
	defer observer(t, folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-", pid), func(verb, arg string) string {
		return `{"status":"ok","nodes":[{"i":0,"p":-1}]}`
	})()
	// The wait only bounds a hang: the fake observer is a goroutine of this process, so how soon a loaded runner schedules it
	// decides nothing (12-09: the 1 s it had ran out under -race in a full check).
	reply, err := mailbox.HostedCommand(context.Background(), pid, "tree", "all", 30*time.Second)
	if err != nil || !strings.Contains(string(reply), `"nodes"`) {
		t.Fatalf("%s %v", reply, err)
	}
	if _, err := os.Stat(filepath.Join(folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-1.txt", pid))); err != nil {
		t.Fatalf("hosted commands count from 1: %v", err)
	}
	if _, err := mailbox.HostedCommand(context.Background(), pid+1, "tree", "", 40*time.Millisecond); !errors.Is(err, ax.ErrNoAnswer) {
		t.Fatalf("a process that does not answer is ErrNoAnswer, got %v", err)
	}
}

func TestCompleteAddsHostedTreesPlacementOcclusionAndTheAlert(t *testing.T) {
	mailbox, folder := newMailbox(t)
	pid := os.Getpid()
	_ = os.WriteFile(filepath.Join(folder, fmt.Sprintf("frostline-hosted-%d.ready", pid)), []byte("/x/ShareSheet"), 0o600)
	_ = os.WriteFile(filepath.Join(folder, "frostline-system-alert.json"),
		[]byte(`{"state":"visible","title":"Allow?","message":"m","serial":3,"buttons":[{"title":"Allow"}]}`), 0o600)
	hostedNode := `{"i":0,"p":-1,"d":0,"cls":"UIWindow","f":[0,0,402,260],"c":[201,130],"vis":true,"wi":0},` +
		`{"i":1,"p":0,"d":1,"cls":"UIButton","label":"Copy","f":[10,20,100,40],"c":[60,40],"vis":true,"wi":0,"button":true}`
	stopHosted := observer(t, folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-", pid), func(string, string) string {
		return `{"status":"ok","nodes":[` + hostedNode + `],"windows":[{"f":[0,0,402,260],"ctx":9}],"run_ms":3}`
	})
	defer stopHosted()
	var asked []string
	var mu sync.Mutex
	defer observer(t, folder, "frostline-text-cmd-", func(verb, argument string) string {
		mu.Lock()
		asked = append(asked, verb+" "+argument)
		mu.Unlock()
		switch verb {
		case "remotehosts":
			return `{"status":"ok","hosts":[{"ctx":9,"f":[0,600,402,260]}]}`
		case "hitremote":
			return `{"status":"ok","answers":[0,1],"remote_views":1}`
		}
		return ""
	})()
	resident, err := guest.ValidateTree([]byte(`{"status":"ok","nodes":[{"i":0,"p":-1,"d":0,"cls":"UIWindow","f":[0,0,402,874],"c":[201,437],"vis":true}],` +
		`"windows":[{"f":[0,0,402,874],"ctx":0}]}`))
	if err != nil {
		t.Fatal(err)
	}
	tree, ok := resident.Value()
	if !ok {
		t.Fatal("resident tree")
	}
	full, report := mailbox.Complete(context.Background(), &tree, "")
	if len(report.Hosted) != 1 || report.Hosted[0].Process != "ShareSheet" || report.Hosted[0].Nodes != 2 || len(report.Placed) != 1 ||
		report.Placed[0].DY != 600 || report.Checked != 2 || report.Occluded != 1 {
		t.Fatalf("report %+v", report)
	}
	summary := full.Labels(observe.LabelOptions{Width: 402, Height: 874, Verbose: true})
	if summary.SystemAlert == nil || summary.SystemAlert.Title != "Allow?" || len(summary.SystemAlert.Buttons) != 1 {
		t.Fatalf("alert %+v", summary.SystemAlert)
	}
	var names []string
	for _, row := range summary.Labels {
		names = append(names, row.Label)
	}
	// Copy is covered by the app; the alert's title, message and button are on top
	if strings.Join(names, ",") != "Allow?,m,Allow" {
		t.Fatalf("labels %v (nodes_hidden %v)", names, summary.Hidden)
	}
	if summary.Hidden["occluded"] != 1 {
		t.Fatalf("hidden %v", summary.Hidden)
	}
	mu.Lock()
	before := slices.Clone(asked)
	mu.Unlock()
	// the same program as a sheet of iOS's own: it is above the app, so nothing of the app covers it, and the look names it
	_ = os.WriteFile(filepath.Join(folder, "frostline-system-sheet.json"), fmt.Appendf(nil, `{"pid":%d,"service":"com.apple.LocalAuthenticationUIService","up":true}`, pid), 0o600)
	_ = os.Remove(filepath.Join(folder, "frostline-system-alert.json"))
	full, report = mailbox.Complete(context.Background(), &tree, "")
	summary = full.Labels(observe.LabelOptions{Width: 402, Height: 874, Verbose: true})
	if summary.SystemSheet == nil || summary.SystemSheet.Name != "Face ID" || len(summary.Labels) != 1 || summary.Labels[0].Label != "Copy" || report.Occluded != 0 {
		t.Fatalf("a sheet above the app: %+v %+v %+v", summary.SystemSheet, summary.Labels, report)
	}
	mu.Lock()
	defer mu.Unlock()
	asked = before
	if len(asked) != 2 || asked[0] != "remotehosts " || asked[1] != "hitremote 60,640;201,730" {
		t.Fatalf("asked %q", asked)
	}
}

// What a view service shows that gives no tree may be on the screen: the screen says so. One that shows nothing says nothing.
func TestAHostedProcessThatGivesNoTreeIsSaid(t *testing.T) {
	const unread = "part of the app was not read: ShareSheet answered too slowly"
	for name, c := range map[string]struct{ reply, want string }{
		"no answer":                 {"", unread},
		"an answer that is none":    {`{"status":"busy"}`, unread},
		"nodes that are none":       {`{"status":"ok","nodes":["x"]}`, unread},
		"nothing shown":             {`{"status":"ok","nodes":[]}`, ""},
		"no time for the first one": {`{"status":"ok","nodes":[],"ax_budget_hit":1}`, "part of the app was not read: there was no time for all of it in one look"},
		"only the rest of it":       {`{"status":"ok","nodes":[],"ax_rest":1}`, "part of the app was not read: this look has only what the last one had no time for"},
		"it ended meanwhile":        {"gone", ""},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			mailbox, folder := newMailbox(t)
			var ended atomic.Bool
			mailbox.Alive = func(int) bool { return !ended.Load() }
			if c.reply == "" || c.reply == "gone" {
				mailbox.Hosted = 300 * time.Millisecond // it is waited for in vain
			}
			pid := os.Getpid()
			if err := os.WriteFile(filepath.Join(folder, fmt.Sprintf("frostline-hosted-%d.ready", pid)), []byte("/x/ShareSheet"), 0o600); err != nil {
				t.Fatal(err)
			}
			defer observer(t, folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-", pid), func(string, string) string {
				if c.reply == "gone" {
					ended.Store(true)
					return ""
				}
				return c.reply
			})()
			resident, err := guest.ValidateTree([]byte(`{"status":"ok","nodes":[{"i":0,"p":-1,"d":0,"cls":"UIWindow","f":[0,0,402,874],"c":[201,437],"vis":true}]}`))
			if err != nil {
				t.Fatal(err)
			}
			tree, _ := resident.Value()
			full, report := mailbox.Complete(t.Context(), &tree, "")
			if got := full.Cut().Unread(); got != c.want || len(full.Nodes()) != 1 || len(report.Hosted) != 0 {
				t.Errorf("unread %q, want %q; %d nodes, report %+v", got, c.want, len(full.Nodes()), report)
			}
		})
	}
}

// Typing into a view of another process knows when it saw only a part of it.
func TestTypingKnowsOfACutHostedTree(t *testing.T) {
	const nodes = `"nodes":[{"i":0,"p":-1,"d":0,"cls":"UIWindow","f":[0,0,402,874],"c":[201,437],"vis":true}]`
	for name, c := range map[string]struct {
		reply string
		cut   bool
	}{
		"whole": {`{"status":"ok",` + nodes + `}`, false},
		"cut":   {`{"status":"ok","ax_budget_hit":1,` + nodes + `}`, true},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			mailbox, folder := newMailbox(t)
			pid := os.Getpid()
			if err := os.WriteFile(filepath.Join(folder, fmt.Sprintf("frostline-hosted-%d.ready", pid)), []byte("/x/ShareSheet"), 0o600); err != nil {
				t.Fatal(err)
			}
			defer observer(t, folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-", pid), func(string, string) string { return c.reply })()
			tree, err := hostfacts.TypistOf(mailbox).Tree(t.Context(), "", pid, false)
			if err != nil || len(tree.Nodes) != 1 || tree.Truncated != c.cut {
				t.Errorf("%d nodes, truncated %v, %v; want one node, truncated %v", len(tree.Nodes), tree.Truncated, err, c.cut)
			}
		})
	}
}

// Every reader of a tree tells the observer how long it waits, so that the look ends before the reader gives up. Other commands are
// left as they are.
func TestATreeCommandSaysHowLongItsReaderWaits(t *testing.T) {
	mailbox, folder := newMailbox(t)
	pid := os.Getpid()
	short, cancel := context.WithTimeout(t.Context(), 60*time.Second)
	defer cancel()
	echo := func(verb, argument string) string { return fmt.Sprintf(`{"echo":%q}`, verb+"|"+argument) }
	defer observer(t, folder, "frostline-text-cmd-", echo)()
	defer observer(t, folder, fmt.Sprintf("frostline-hosted-%d-text-cmd-", pid), echo)()
	ask := func(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error) {
		return mailbox.Command(ctx, verb, argument, wait)
	}
	hosted := func(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error) {
		return mailbox.HostedCommand(ctx, pid, verb, argument, wait)
	}
	for _, c := range []struct {
		ask            func(context.Context, string, string, time.Duration) (json.RawMessage, error)
		verb, argument string
		want           string
	}{
		{ask, "tree", "", "tree|wait=40000"},
		{ask, "tree", "noax noweb", "tree|noax noweb wait=40000"},
		{hosted, "tree", "all", "tree|all wait=40000"},
		{ask, "hitnodes", "1,2", "hitnodes|1,2"},
	} {
		reply, err := c.ask(t.Context(), c.verb, c.argument, 40*time.Second)
		if want := fmt.Sprintf(`{"echo":%q}`, c.want); err != nil || string(reply) != want {
			t.Errorf("%s, want %s (%v)", reply, want, err)
		}
	}
	reply, err := mailbox.Command(short, "tree", "all", time.Hour) // its caller waits a minute only
	var said struct{ Echo string }
	if err != nil || json.Unmarshal(reply, &said) != nil {
		t.Fatalf("%s %v", reply, err)
	}
	if ms, convErr := strconv.Atoi(strings.TrimPrefix(said.Echo, "tree|all wait=")); convErr != nil || ms < 1 || ms > 60000 {
		t.Errorf("said %q", said.Echo)
	}
}

// The bounds the fakes are spared are the product's: a unit whose freeze is never reported fails after 1 s, and a hosted process
// that never answers after 4 s. TestMain raises the first for the rest of the package, so this runs in a process of its own with
// that override off. A wait under the bound fails, and so does one as long as the override (30 s): a loaded runner may stretch a
// bound, never shorten it.
func TestTheRealFreezeAndHostedLimits(t *testing.T) {
	if os.Getenv(hostfacts.RealLimitsEnv) == "" {
		child := exec.CommandContext(t.Context(), os.Args[0], hostfacts.RealLimitsRun, "-test.count=1", "-test.v") //nolint:gosec // this test binary
		child.Env = append(os.Environ(), hostfacts.RealLimitsEnv+"=1")
		out, err := child.CombinedOutput()
		if err == nil && strings.Contains(string(out), "--- SKIP: TestTheRealFreezeAndHostedLimits") {
			t.Skipf("the child skipped:\n%s", out)
		}
		if err != nil || !strings.Contains(string(out), "--- PASS: TestTheRealFreezeAndHostedLimits") {
			t.Fatalf("with the product's bounds: %v\n%s", err, out)
		}
		return
	}
	mailbox, _ := newMailbox(t)
	mailbox.Hosted = 0 // the product's own
	if freeze, hosted := hostfacts.ForkFreezeWait(), mailbox.HostedWait(); freeze != time.Second || hosted != 4*time.Second {
		t.Fatalf("bounds %s and %s, want 1s and 4s", freeze, hosted)
	}
	unit := t.TempDir() // a unit whose kernel never answers: cgroup.events keeps saying frozen 0
	for name, body := range map[string]string{"cgroup.freeze": "0", "cgroup.events": "populated 1\nfrozen 0\n"} {
		if err := os.WriteFile(filepath.Join(unit, name), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	began := time.Now()
	err := hostfacts.FreezeUnit(unit, true)
	if err != nil && strings.Contains(err.Error(), "watch cgroup.events") && (errors.Is(err, syscall.EMFILE) || errors.Is(err, syscall.ENOSPC)) {
		t.Skipf("no inotify watch for the fake unit; the user's inotify instances or watches are used up: %v", err) // REV-2501 NOTE-C
	}
	if took := time.Since(began); err == nil || !strings.Contains(err.Error(), "did not report frozen 1") || took < time.Second || took >= 25*time.Second {
		t.Errorf("a freeze never reported: %v after %s, want the 1 s bound", err, took)
	}
	began = time.Now()
	_, err = mailbox.HostedCommand(t.Context(), os.Getpid()+1, "tree", "", mailbox.HostedWait())
	if took := time.Since(began); !errors.Is(err, ax.ErrNoAnswer) || took < 4*time.Second || took >= 25*time.Second {
		t.Errorf("a hosted process that never answers: %v after %s, want the 4 s bound", err, took)
	}
}

// A command its caller gave up on leaves no text behind and is never run late: unclaimed, it becomes the
// inert "expired" command, which keeps the observer's channel moving; claimed, its files go, a late answer's too.
func TestForgottenCommandLeavesNoTextAndRunsNothingLate(t *testing.T) {
	mailbox, folder := newMailbox(t)
	_, err := mailbox.Exchange(context.Background(), "pasteboard-write", "1\n6\ns3cret", 50*time.Millisecond, true)
	var stall *ax.StallError
	if !errors.As(err, &stall) {
		t.Fatalf("an unanswered command: %v", err)
	}
	body, err := os.ReadFile(filepath.Join(folder, "frostline-text-cmd-1.txt")) //nolint:gosec // a test folder
	if err != nil || string(body) != ax.ExpiredVerb+"\n" {
		t.Fatalf("the unclaimed command is %q (%v), want the inert one", body, err)
	}

	// claimed, and given up on before any answer: the claim goes. The caller gives up (cancels) only once the observer has claimed,
	// so the test holds the order the code handles however busy the box is; a fixed 100 ms wait let a late claim land on the
	// already expired command and stay (a loaded check box, 12-13).
	claimed := filepath.Join(folder, "frostline-text-cmd-2")
	gaveUp, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		defer cancel()
		claim(t, claimed)
	}()
	if _, err = mailbox.Exchange(gaveUp, "pasteboard-read", "1", time.Minute, true); err == nil {
		t.Fatal("answered with no answer")
	}
	<-done
	left, _ := filepath.Glob(filepath.Join(folder, "frostline-text-*-2.*"))
	if len(left) != 0 {
		t.Fatalf("files of the forgotten claimed command stayed: %v", left)
	}

	// claimed and answered in time: the answer (the clipboard's text) does not stay either
	answered := filepath.Join(folder, "frostline-text-cmd-3")
	go func() {
		claim(t, answered)
		_ = os.WriteFile(filepath.Join(folder, "frostline-text-result-3.json"), []byte(`{"status":"ok","text":"s3cret"}`), 0o600)
	}()
	if reply, err := mailbox.Exchange(context.Background(), "pasteboard-read", "1", time.Minute, true); err != nil ||
		!strings.Contains(string(reply), "s3cret") {
		t.Fatalf("an answered command: %s, %v", reply, err)
	}
	if left, _ = filepath.Glob(filepath.Join(folder, "frostline-text-*-3.*")); len(left) != 0 {
		t.Fatalf("files of the answered command stayed: %v", left)
	}
	if left, _ = filepath.Glob(filepath.Join(folder, ".frostline-text-*")); len(left) != 0 {
		t.Fatalf("a staging file (the swapped-out text) stayed: %v", left)
	}
}

// forget removes a claimed command's claim before its answer: the observer takes back an answer it renamed in
// once the claim is gone, so with the answer removed first, one renamed in between would see its claim and stay.
func TestForgetRemovesTheClaimBeforeTheAnswer(t *testing.T) {
	mailbox, folder := newMailbox(t)
	watch, err := syscall.InotifyInit1(syscall.IN_NONBLOCK | syscall.IN_CLOEXEC)
	if err != nil {
		t.Skipf("no inotify here: %v", err)
	}
	defer func() { _ = syscall.Close(watch) }()
	if _, err = syscall.InotifyAddWatch(watch, folder, syscall.IN_DELETE); err != nil {
		t.Fatal(err)
	}
	claimed := filepath.Join(folder, "frostline-text-cmd-1")
	go func() {
		for range 500 {
			if os.Rename(claimed+".txt", claimed+".taken") == nil {
				_ = os.WriteFile(filepath.Join(folder, "frostline-text-result-1.json"), []byte(`{"status":"ok","text":"s3cret"}`), 0o600)
				return
			}
			time.Sleep(time.Millisecond)
		}
	}()
	if _, err = mailbox.Exchange(context.Background(), "pasteboard-read", "1", 2*time.Second, true); err != nil {
		t.Fatalf("an answered command: %v", err)
	}
	var removed []string
	buf := make([]byte, 64<<10)
	n, _ := syscall.Read(watch, buf)
	for off := 0; n > 0 && off+syscall.SizeofInotifyEvent <= n; {
		event := (*syscall.InotifyEvent)(unsafe.Pointer(&buf[off])) //nolint:gosec // the kernel's event layout
		name := buf[off+syscall.SizeofInotifyEvent : off+syscall.SizeofInotifyEvent+int(event.Len)]
		removed = append(removed, strings.TrimRight(string(name), "\x00"))
		off += syscall.SizeofInotifyEvent + int(event.Len)
	}
	claim, answer := slices.Index(removed, "frostline-text-cmd-1.taken"), slices.Index(removed, "frostline-text-result-1.json")
	if claim < 0 || answer < 0 || claim > answer {
		t.Fatalf("forget removed %v: the claim must go before the answer", removed)
	}
}

// claim takes command file BASE.txt as the observer does (rename to BASE.taken), as soon as it is there: at most 30 s, a bound a
// passing run never reaches.
func claim(t *testing.T, base string) {
	for deadline := time.Now().Add(30 * time.Second); time.Now().Before(deadline); time.Sleep(time.Millisecond) {
		if os.Rename(base+".txt", base+".taken") == nil {
			return
		}
	}
	t.Errorf("%s.txt never appeared to be claimed", base)
}
