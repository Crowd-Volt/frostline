//go:build linux

package coderun

import (
	"cmp"
	"context"
	"fmt"
	"io"
	"strings"

	"frostline/codemode/run"
	"frostline/codemode/runjson"
	"frostline/domain/nextstep"
)

// sandboxRequest is the self-check's run: one line printed, no device call.
func sandboxRequest() *run.Request {
	return &run.Request{Script: `console.log("contained")`, Lang: "js", Timeout: 20, OutTokens: run.DefaultOutTokens, MaxCalls: 1}
}

// sandboxNoDevice is the self-check's front: it reaches no device and answers every call with a refusal.
func sandboxNoDevice(_ context.Context, _, _ []string, _ []byte, stdout io.Writer) int {
	_, _ = fmt.Fprintln(stdout, `{"ok":false,"error":"usage","message":"the sandbox self-check makes no device calls"}`)
	return 2
}

// sandboxRow classifies the self-check's run result as doctor's row, run as who; abi reads the kernel's Landlock ABI once the
// worker ran.
func sandboxRow(out runjson.Object, who string, abi func() int) runjson.Object {
	row := map[string]any{"name": SandboxCheckName}
	finish := func(status, saw string, fix any) map[string]any {
		row["status"], row["saw"], row["fix"] = status, saw, fix
		return row
	}
	if runjson.Truthy(out["ok"]) && strings.TrimSpace(runjson.Text(out["stdout"])) == "contained" {
		abi := abi()
		saw := fmt.Sprintf("the contained worker ran as %s with no user namespace: Landlock ABI %d, seccomp, no_new_privs, a systemd scope", who, abi)
		switch {
		case abi < 4: // the worker refuses such a kernel itself; a reading this low means the probe here is wrong
			return finish("fail", saw+"; the Landlock ABI reads below 4",
				"boot Linux 6.7 or newer with landlock in the lsm= boot list (check: cat /sys/kernel/security/lsm)")
		case abi >= 6:
			return finish("ok", saw, nil)
		}
		return finish("warn", saw+"; signals and abstract sockets are refused by seccomp alone (Landlock scopes need ABI 6)",
			"boot Linux 6.12 or newer for the second layer (Ubuntu 24.04: sudo apt-get install -y linux-generic-hwe-24.04)")
	}
	kind := runjson.Text(out["error"])
	if kind == "" {
		kind = "script-error"
	}
	said := runjson.Text(out["message"])
	if said == "" {
		said = runjson.Text(out["stdout"])
	}
	message := string([]rune(run.DisplaySafe(said))[:min(300, len([]rune(run.DisplaySafe(said))))])
	if kind == "busy" {
		return finish("warn", "not checked: a code-mode run of "+who+" holds every run slot", "frostline doctor   (again once your runs have ended)")
	}
	var fix string
	switch next := fixOf(saidIn(out)); {
	case out["phase"] == "systemd-user-scope":
		fix = fmt.Sprintf("sudo loginctl enable-linger %s   (gives %s a systemd user manager with delegated cgroups)", who, who)
	case strings.Contains(message, "Landlock"):
		fix = "boot Linux 6.7 or newer with landlock in the lsm= boot list (check: cat /sys/kernel/security/lsm)"
	case next != "":
		fix = next
	case strings.Contains(message, "frostline-goru"):
		fix = "sudo ./install.sh --yes --kit KIT.tar   (reinstalls the pinned worker)"
	default:
		fix = "frostline report --out /tmp   (attach the bundle to an issue)"
	}
	return finish("fail", fmt.Sprintf("the contained worker did not start as %s (%s): %s", who, kind, message), fix)
}

// fixOf is a next step in one line, as a check's fix holds it: the command, then the words.
func fixOf(said nextstep.Said) string {
	if said.Next != "" && said.Hint != "" {
		return said.Next + "   (" + said.Hint + ")"
	}
	return cmp.Or(said.Next, said.Hint)
}
