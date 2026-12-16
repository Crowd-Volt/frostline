//go:build linux

package coderun

import (
	"context"
	"strings"
	"testing"
	"time"

	"frostline/codemode/run"
	"frostline/codemode/runjson"
)

// The doctor's Code Mode row (test_codemode_doctor.SandboxCheckRow, ported): how the self-check's run result reads as a row.

func sandboxOutcome(fields runjson.Object) runjson.Object {
	out := runjson.Object{"ok": false, "cmd": "run"}
	for k, v := range fields {
		out[k] = v
	}
	return out
}

func abiOf(n int) func() int { return func() int { return n } }

func TestGuestSandboxRequestReachesNoDevice(t *testing.T) {
	req := sandboxRequest()
	if !strings.Contains(req.Script, "console.log") || req.Device != "" || req.MaxCalls != 1 {
		t.Fatalf("the self-check's request %+v, want a console.log on no device with one call at most", req)
	}
	exec := &run.Exec{Front: sandboxNoDevice}
	exec.Start(time.Now().Add(time.Minute), "r")
	reply, ok := exec.Call(context.Background(), []string{"--json", "tap", "x"}, run.CallOptions{}).(map[string]any)
	if !ok || reply["ok"] != false {
		t.Fatalf("the self-check's front answered %v, want a refusal", reply)
	}
}

func TestGuestSandboxStartedWorkerIsOkAndOldLandlockWarns(t *testing.T) {
	good := sandboxOutcome(runjson.Object{"ok": true, "stdout": "contained\n"})
	row := sandboxRow(good, "member", abiOf(7))
	if row["name"] != SandboxCheckName || row["status"] != "ok" || row["fix"] != nil {
		t.Fatalf("row %v, want ok with no fix", row)
	}
	if saw := runjson.Text(row["saw"]); !strings.Contains(saw, "no user namespace") || !strings.Contains(saw, "as member") {
		t.Fatalf("saw %q", saw)
	}
	row = sandboxRow(good, "member", abiOf(0))
	if row["status"] != "fail" || !strings.Contains(runjson.Text(row["fix"]), "cat /sys/kernel/security/lsm") {
		t.Fatalf("ABI 0: %v", row)
	}
	row = sandboxRow(good, "member", abiOf(5))
	if row["status"] != "warn" || !strings.Contains(runjson.Text(row["saw"]), "seccomp alone") ||
		!strings.Contains(runjson.Text(row["fix"]), "sudo apt-get install -y linux-generic-hwe-24.04") {
		t.Fatalf("ABI 5: %v", row)
	}
	asked := false
	row = sandboxRow(sandboxOutcome(runjson.Object{"ok": true, "stdout": "escaped\n"}), "member", func() int { asked = true; return 7 })
	if row["status"] != "fail" || asked {
		t.Fatalf("a run that printed something else: %v (ABI read: %v)", row, asked)
	}
}

func TestGuestSandboxEveryFailureNamesARealCommand(t *testing.T) {
	cases := []struct {
		out     runjson.Object
		command string
	}{
		{runjson.Object{"error": "sandbox-unavailable", "message": "no scope", "phase": "systemd-user-scope"}, "sudo loginctl enable-linger member"},
		{runjson.Object{"error": "sandbox-unavailable", "message": "containment: Landlock is unavailable (EOPNOTSUPP)"}, "cat /sys/kernel/security/lsm"},
		{runjson.Object{"error": "sandbox-unavailable", "message": "/usr/bin/setpriv not found", "next": "sudo apt-get install -y util-linux coreutils"},
			"sudo apt-get install -y util-linux coreutils"},
		{runjson.Object{"error": "sandbox-unavailable", "message": "frostline-goru digest does not match the kit pin"}, "sudo ./install.sh --yes --kit KIT.tar"},
		{runjson.Object{"error": "script-error", "message": "odd"}, "frostline report --out /tmp"},
	}
	for _, c := range cases {
		row := sandboxRow(sandboxOutcome(c.out), "member", abiOf(7))
		fix, saw := runjson.Text(row["fix"]), runjson.Text(row["saw"])
		if row["status"] != "fail" || !strings.Contains(fix, c.command) {
			t.Errorf("%v: row %v, want a failure naming %q", c.out, row, c.command)
		}
		if strings.Contains(fix, "sandbox install") || strings.Contains(fix+saw, "bwrap") {
			t.Errorf("%v: the row names a retired fix: %v", c.out, row)
		}
		if want := "(" + runjson.Text(c.out["error"]) + "): " + runjson.Text(c.out["message"]); !strings.Contains(saw, want) {
			t.Errorf("%v: saw %q, want it to carry %q", c.out, saw, want)
		}
	}
	busy := sandboxRow(sandboxOutcome(runjson.Object{"error": "busy", "message": "slots"}), "member", abiOf(7))
	if fields := strings.Fields(runjson.Text(busy["fix"])); busy["status"] != "warn" || len(fields) < 2 || fields[0] != "frostline" || fields[1] != "doctor" {
		t.Fatalf("busy: %v, want a warning to run frostline doctor again", busy)
	}
}
