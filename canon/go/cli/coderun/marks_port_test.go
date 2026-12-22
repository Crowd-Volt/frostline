//go:build linux

package coderun

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os"
	"os/user"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/cli/arbiter"
	"frostline/codemode/run"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
)

// test_codemode_session_marks (REVIEW-2006 G1, G2) and the caller-side cases of test_run_broker: what every inner call of a
// run carries to the front, and how a run is admitted.

// bkMarked is an MCP session's markers: the front marks each inner call run_owner_only with the session.
func bkMarked() []string { return []string{"FROSTLINE_MCP_CHILD=1", "FROSTLINE_SESSION=sessa"} }

// bkFront answers every inner call with reply and keeps its words and environment.
type bkFront struct {
	reply   string
	argv    [][]string
	environ [][]string
}

func (f *bkFront) call(_ context.Context, argv, environ []string, _ []byte, stdout io.Writer) int {
	f.argv = append(f.argv, slices.Clone(argv))
	f.environ = append(f.environ, slices.Clone(environ))
	_, _ = io.WriteString(stdout, f.reply+"\n")
	return 0
}

func bkFlow(t *testing.T, environ []string, device string, uid int) (*bkFront, int, runjson.Object) {
	t.Helper()
	front := &bkFront{reply: `{"ok": true, "cmd": "test", "steps": []}`}
	r := &Runner{Front: front.call, Environ: environ, UID: uid}
	var stdout bytes.Buffer
	code := r.Run(context.Background(), &Call{Stdin: strings.NewReader("appId: x\n---\n- stopApp\n"), Stdout: &stdout, Stderr: io.Discard,
		Device: &device, Words: []string{"--lang", "flow", "--timeout", "30", "-"}, JSON: true})
	out, _ := runjson.DecodeObject(bytes.TrimSpace(stdout.Bytes()))
	return front, code, out
}

func TestBkAFlowsCallCarriesTheSessionUnderEveryMarker(t *testing.T) {
	for _, extra := range [][]string{nil, {"SSH_ORIGINAL_COMMAND=frostline mcp"}, {"FROSTLINE_SERVE_CHILD=1"}} {
		marks := append(bkMarked(), extra...)
		front, code, out := bkFlow(t, append([]string{"PATH=/usr/bin", "USER=alice"}, marks...), "a-sessb", 1000)
		if code != 0 || len(front.argv) != 1 {
			t.Fatalf("%q: exit %d, calls %q, %v", extra, code, front.argv, out)
		}
		argv := front.argv[0]
		if at := slices.Index(argv, "--device"); at < 0 || argv[at+1] != "a-sessb" {
			t.Fatalf("%q: the flow's call %q does not name the device", extra, argv)
		}
		for _, mark := range marks {
			if !slices.Contains(front.environ[0], mark) {
				t.Errorf("%q: the flow's call lacks %s: %q", extra, mark, front.environ[0])
			}
		}
	}
}

func TestBkACodeModeCallsEnvKeepsThem(t *testing.T) {
	environ := append([]string{"PATH=/usr/bin", "USER=alice", "SSH_ORIGINAL_COMMAND=frostline mcp"}, bkMarked()...)
	r := &Runner{Environ: environ, UID: 1000}
	exec := &run.Exec{Base: r.Environ, Env: r.callEnv(false), Hidden: []string{runpolicy.MCPAuthEnv}} // as Run makes it
	got := exec.Environ("r-1")
	for _, want := range append(bkMarked(), "FROSTLINE_RUN_ID=r-1", "FROSTLINE_OUTPUT=json") {
		if !slices.Contains(got, want) {
			t.Errorf("an inner call's environment lacks %s: %q", want, got)
		}
	}
}

// The run drops the token's authority before its inner calls start, so each of them (a script's calls and a flow's `test flow`)
// carries the pin marker instead: the front then marks the call pinned for the core. An unpinned token's run, an administrator's
// and the member's own carry none.
func TestBkAPinnedTokensRunGivesItsInnerCallsThePinMarker(t *testing.T) {
	uid := os.Getuid()
	if uid == 0 {
		t.Skip("a run is refused as root")
	}
	identity := `"uid": ` + strconv.Itoa(uid) + `, "name": "agent", "hash": "` + strings.Repeat("a", 64) + `"`
	for _, tc := range []struct {
		name, authority string
		pinned          bool
	}{
		{"pinned", `{` + identity + `, "scopes": ["drive"], "devices": ["test1"]}`, true},
		{"unpinned", `{` + identity + `, "scopes": ["drive"], "devices": []}`, false},
		{"admin", `{"uid": ` + strconv.Itoa(uid) + `, "scopes": ["admin"], "devices": []}`, false},
		{"own", "", false},
	} {
		environ := []string{"PATH=/usr/bin", "USER=alice"}
		if tc.authority != "" {
			environ = append(environ, runpolicy.MCPAuthEnv+"="+tc.authority)
		}
		front, code, out := bkFlow(t, environ, "test1", uid)
		if code != 0 || len(front.environ) != 1 {
			t.Fatalf("%s: exit %d, calls %q, %v", tc.name, code, front.argv, out)
		}
		called := LookupIn(front.environ[0])
		if _, leaked := called(runpolicy.MCPAuthEnv); leaked {
			t.Errorf("%s: the inner call holds the run's authority", tc.name)
		}
		if pin, _ := called("FROSTLINE_PINNED"); (pin == "1") != tc.pinned {
			t.Errorf("%s: FROSTLINE_PINNED=%q, want pinned %v", tc.name, pin, tc.pinned)
		}
		// a script's inner calls read the same environment (Run makes one Exec for both kinds)
		r := &Runner{Environ: environ, UID: uid}
		if got := r.callEnv(tc.pinned)["FROSTLINE_PINNED"]; (got == "1") != tc.pinned {
			t.Errorf("%s: a script's calls are pinned %q", tc.name, got)
		}
	}
}

// The run ceiling's base on a personal box: the account's own live devices, the owner-less solo session's too; at least one.
func TestBkMemberDevicesUpCountsOwnLiveDevicesOnly(t *testing.T) {
	if _, err := os.Stat("/run/frostline-nsd/nsd.sock"); err == nil {
		t.Skip("a box with an arbiter answers its slots first")
	}
	me, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	owner := string(runjson.Encode(me.Username))
	for _, tc := range []struct {
		rows string
		want int
	}{
		{`{"devices": [{"device": "a", "owner": ` + owner + `, "state": "ready"}, {"device": "b", "owner": ` + owner + `, "state": "launching"},
			{"device": "c", "owner": ` + owner + `, "state": "ended"}, {"device": "d", "owner": "lee-not-me", "state": "ready"},
			{"device": "e", "owner": ` + owner + `, "state": "orphaned"}, {"device": "bg", "owner": null, "internal": true, "state": "ready"},
			{"device": null, "owner": null, "state": "ready"}]}`, 3}, // a, b and the owner-less solo session
		{`{}`, 1},
		{`{"devices": [{"device": "d", "owner": "lee-not-me", "state": "ready"}]}`, 1},
	} {
		front := &bkFront{reply: strings.ReplaceAll(tc.rows, "\n", "")}
		exec := &run.Exec{Front: front.call}
		exec.Start(time.Now().Add(time.Minute), "r-1") // a run asks within its own time
		if got := DevicesUp(context.Background(), exec); got != tc.want {
			t.Errorf("DevicesUp(%s) = %d, want %d", tc.rows, got, tc.want)
		}
		if len(front.argv) != 1 || !slices.Contains(front.argv[0], "device") || !slices.Contains(front.argv[0], "list") {
			t.Errorf("listed with %q", front.argv)
		}
	}
}

// `frostline run --wait 7 --timeout 5 --lang js` waits up to 7 s for its slot.
func TestBkRunWordsKeepTheWait(t *testing.T) {
	o, problem := parse([]string{"--wait", "7", "--timeout", "5", "--lang", "js"}, true)
	if o == nil || o.wait != "7" || o.timeout != "5" || o.lang == nil || *o.lang != "js" {
		t.Fatalf("parse: %+v %q", o, problem)
	}
}

// Eight agents with one phone each: an agent's list shows its own device only, and the account's eight scripts run at once. Before
// account_live each of them counted one device, so the account's third script was refused with eight devices up.
func TestEightAgentsWithADeviceEachRunAtOnce(t *testing.T) {
	if reply, err := (&arbiter.Client{}).Call(t.Context(), "slot.status", nil); err == nil {
		if _, named := slotsOf(reply.Fields); named {
			t.Skip("a team box answers this account's slots first")
		}
	}
	state := t.TempDir()
	start := func(device, extra string) (*run.Locks, *run.Busy) {
		front := &bkFront{reply: `{"ok": true, "devices": [{"device": "` + device + `", "owner": null, "state": "ready"}], "live": 1` + extra + `}`}
		exec := &run.Exec{Front: front.call}
		exec.Start(time.Now().Add(time.Minute), "r-"+device)
		return run.Acquire(context.Background(), &run.Admission{State: state, Device: device, RunID: "r-" + device,
			DevicesUp: func() int { return DevicesUp(context.Background(), exec) }})
	}
	for k := range 8 {
		locks, busy := start(fmt.Sprintf("phone-%d", k), `, "account_live": 8`)
		if locks == nil {
			t.Fatalf("agent %d of 8 was refused: %+v", k+1, busy)
		}
		t.Cleanup(locks.Release)
	}
	// one more than the devices up, as for one agent with eight devices; the tenth is refused, with the limit it met
	ninth, busy := start("phone-8", `, "account_live": 8`)
	if ninth == nil {
		t.Fatalf("the ninth: %+v", busy)
	}
	t.Cleanup(ninth.Release)
	tenth, busy := start("phone-9", `, "account_live": 8`)
	if tenth != nil || busy == nil || busy.Ceiling != 9 {
		t.Fatalf("the tenth: %v %+v", tenth, busy)
	}
	// a phone that comes up later raises the limit at once: the count is asked anew by every script
	later, busy := start("phone-9", `, "account_live": 9`)
	if later == nil {
		t.Fatalf("after another device came up: %+v", busy)
	}
	later.Release()
}
