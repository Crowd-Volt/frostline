package local

import (
	"context"
	"errors"
	"fmt"
	"net"
	"path/filepath"
	"strings"
	"testing"
	"time"

	boxapi "frostline/api/local"
	"frostline/api/wire"
)

// The core's words are the reason only while systemd says that the core failed, and failed just now, and only those of that very start.
func TestWhyTheCoreEnded(t *testing.T) {
	const now = 1000 * time.Second
	show := func(state, start, at string) string {
		return "Result=exit-code\nExecMainStatus=1\nInactiveEnterTimestampMonotonic=" + at + "\nActiveState=" + state + "\nInvocationID=" + start + "\n"
	}
	words := func(start string) string {
		if start == "today" {
			return "the disk is full"
		}
		return ""
	}
	const silent = "it ended before it could say why (exit-code, status 1)"
	for name, c := range map[string]struct{ show, want string }{
		"it failed and said why":            {show("failed", "today", "999000000"), "the disk is full"},
		"the words are of an earlier start": {show("failed", "another", "999000000"), silent},
		"systemd names no start":            {show("failed", "", "999000000"), silent},
		"it failed as long ago as counts":   {show("failed", "today", "910000000"), "the disk is full"},
		"its program is not there": {"ActiveState=failed\nResult=start-limit-hit\nExecMainStatus=203\nInvocationID=x\nInactiveEnterTimestampMonotonic=999000000\n",
			"it cannot be started: its program is not there or does not run on this machine, as after an install that did not finish (status 203)"},
		"it failed long ago and its socket is given up": {show("failed", "today", "9000000") + "\nResult=service-start-limit-hit\nActiveState=failed\n", "the disk is full"},
		"it failed long ago, its socket listens":        {show("failed", "today", "9000000") + "\nResult=success\nActiveState=active\n", ""},
		"its socket is given up, it runs again":         {show("active", "today", "9000000") + "\nActiveState=failed\n", ""},
		"it failed before this call":                    {show("failed", "today", "909000000"), ""},
		"it runs":                                       {show("active", "today", "999000000"), ""},
		"it was stopped":                                {show("inactive", "today", "999000000"), ""},
		"it starts":                                     {show("activating", "today", "999000000"), ""},
		"systemd does not say when":                     {show("failed", "today", "0"), ""},
		"systemd says something else":                   {"Failed to connect to bus\n", ""},
		"systemd says nothing":                          {"", ""},
		"the same in another order of lines":            {strings.Join([]string{"InvocationID=today", "ActiveState=failed", "InactiveEnterTimestampMonotonic=999000000"}, "\n"), "the disk is full"},
	} {
		t.Run(name, func(t *testing.T) {
			if got := whyEnded(c.show, now, words); got != c.want {
				t.Errorf("%q, want %q", got, c.want)
			}
		})
	}
}

// A start that left no words of its own is told by the last line its programs printed: the launcher's refusal, never systemd's own lines, another
// start's, or the running log of a core that went well. MEASURED 12-24: the command said "status 2" while the journal had the whole reason.
func TestTheLastLineOfAStart(t *testing.T) {
	entry := func(transport, start, message string) string {
		return `{"_TRANSPORT":"` + transport + `","_SYSTEMD_INVOCATION_ID":"` + start + `","MESSAGE":` + message + "}\n"
	}
	log := entry("stdout", "old", `"an earlier start"`) +
		entry("stdout", "now", `"frostline-launch: refused: this service runs the kit B, not A"`) +
		entry("stdout", "now", `"time=2026-12-24T23:36:07.882Z level=INFO msg=lifecycle"`) +
		entry("stdout", "now", `[102,111]`) + entry("stdout", "now", `""`) +
		entry("stdout", "broken", `"panic: no store"`) + entry("stdout", "broken", `"main.main()"`) +
		entry("journal", "now", `"Main process exited, code=exited, status=2/INVALIDARGUMENT"`) + "no JSON\n"
	for start, want := range map[string]string{"now": "frostline-launch: refused: this service runs the kit B, not A", "old": "an earlier start", "broken": "panic: no store", "none": ""} {
		if got := lastLine([]byte(log), start); got != want {
			t.Errorf("%s: %q, want %q", start, got, want)
		}
	}
}

// Only a call that was cut asks why: one that fails for a reason of its own keeps it, and one that went well has none.
func TestOnlyACutCallAsksWhy(t *testing.T) {
	client := Client{Ended: func(context.Context) string { return "the disk is full" }}
	own := errors.New("the output is closed")
	for _, err := range []error{own, nil} {
		if _, got := client.whole(t.Context(), wire.Exit{}, err, nil); !errors.Is(got, err) || Refusal("look", got) != nil {
			t.Errorf("%v became %v", err, got)
		}
	}
	if _, got := client.whole(t.Context(), wire.Exit{}, errCut, nil); !errors.Is(got, errCut) || Refusal("look", got) == nil {
		t.Errorf("a cut call: %v", got)
	}
}

const failedLine = "frostline: Frostline's service did not start: %s. It is started again, and this command goes on waiting; journalctl --user -u frostline-core.service -n 20 shows more\n"

// While a call waits, each reason of the core is said once, in its order, and none after the call has its answer.
func TestEachFailureIsSaidOnce(t *testing.T) {
	t.Parallel()
	begun, reasons := time.Now(), []string{"", "the disk is slow", "the disk is slow", "", "the disk is slow", "the disk is full"}
	looks, all := 0, make(chan struct{})
	client := Client{Failed: func(since time.Time) string {
		if since.Before(begun) || since.After(time.Now()) {
			t.Errorf("asked since %v, the call began at %v", since, begun)
		}
		if looks++; looks == len(reasons) {
			close(all)
		}
		return reasons[min(looks, len(reasons))-1]
	}}
	seen := &screen{}
	stop := client.sayFailures(t.Context(), seen, 5*time.Millisecond)
	<-all
	stop()
	stop()
	if got, want := seen.String(), fmt.Sprintf(failedLine, "the disk is slow")+fmt.Sprintf(failedLine, "the disk is full"); got != want {
		t.Errorf("on the screen: %q, want %q", got, want)
	}
	after := looks
	time.Sleep(20 * time.Millisecond)
	if looks != after {
		t.Error("it went on looking")
	}
}

// A look that is under way when the answer comes has ended before the call goes on: nothing is written between the core's own words.
func TestStopWaitsForTheLook(t *testing.T) {
	t.Parallel()
	looks, answer := make(chan struct{}), make(chan struct{})
	client := Client{Failed: func(time.Time) string {
		looks <- struct{}{}
		<-answer
		return "the disk is slow"
	}}
	seen, stopped := &screen{}, make(chan string)
	stop := client.sayFailures(t.Context(), seen, time.Millisecond)
	<-looks
	go func() {
		stop()
		stopped <- seen.String()
	}()
	select {
	case <-stopped:
		t.Error("stop did not wait for the look")
	case <-time.After(20 * time.Millisecond):
	}
	close(answer)
	if got, want := <-stopped, fmt.Sprintf(failedLine, "the disk is slow"); got != want {
		t.Errorf("on the screen: %q, want %q", got, want)
	}
}

// Every command says it, not only `up`, and the core's own words come after it. A core that has answered did start: a call that runs long
// says nothing of the kind.
func TestAWaitingCallSaysWhyTheCoreFails(t *testing.T) {
	const long = failLook + failLook/3
	folder := t.TempDir() // a subtest's own has its name in it, too long for a socket's path
	for name, c := range map[string]struct {
		want        string
		after, busy time.Duration
	}{
		"the answer takes long": {after: long, want: fmt.Sprintf(failedLine, "the disk is slow") + "from the core\n"},
		"the call takes long":   {busy: long, want: "from the core\n"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			if got := screenOfACall(t, filepath.Join(folder, name[4:8]), c.after, c.busy); got != c.want {
				t.Errorf("on the screen: %q, want %q", got, c.want)
			}
		})
	}
}

func screenOfACall(t *testing.T, socket string, after, busy time.Duration) string {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	unix, ok := listener.(*net.UnixListener)
	if !ok {
		t.Fatal("not a Unix socket")
	}
	if err = boxapi.PassSenders(unix); err != nil {
		t.Fatal(err)
	}
	seen := &screen{}
	call := &wire.Call{V: wire.Version, ID: "a", Verb: "look", Cwd: "/", Args: []byte("{}"), Reply: wire.ReplyText, Output: wire.OutputHuman}
	go answer(listener, after, busy)
	client := Client{Socket: socket, Failed: func(time.Time) string { return "the disk is slow" }}
	if _, err = client.Call(t.Context(), call, nil, Streams{Stdout: seen, Stderr: seen}, nil, nil); err != nil {
		t.Fatal(err)
	}
	return seen.String()
}

// The clock is the one systemd's timestamps are of: time since the machine started, without the time it slept.
func TestMonotonicIsTheMachinesClock(t *testing.T) {
	if up := machineUp(); up > 0 {
		if now := monotonic(); now <= 0 || now > up+2*time.Second {
			t.Errorf("monotonic %v, up %v", now, up)
		}
	}
}
