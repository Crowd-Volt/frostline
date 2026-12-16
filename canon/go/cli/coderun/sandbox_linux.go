//go:build linux

package coderun

import (
	"context"
	"os"
	"os/user"
	"strconv"

	"golang.org/x/sys/unix"

	"frostline/codemode/run"
	"frostline/codemode/runjson"
)

// SandboxCheckName is the doctor row's name.
const SandboxCheckName = "code mode sandbox"

// SandboxCheck is `frostline doctor`'s Code Mode row: the real contained worker started once as the calling account, through the
// launcher every run uses (systemd scope, rlimits, no_new_privs, an empty environment, Landlock and seccomp inside the worker),
// as a host-check row {name, status, saw, fix} (frostline_run.sandbox_check). It makes no device call and keeps no journal row.
// Root's switch (run.PolicyFile) is honoured as every run honours it: Code Mode off starts no worker. Root starts none either: a
// run is refused as root.
func SandboxCheck(ctx context.Context, kit, self string) runjson.Object {
	return sandboxCheck(ctx, kit, self, run.PolicyFile, os.Geteuid())
}

func sandboxCheck(ctx context.Context, kit, self, policy string, euid int) runjson.Object {
	if allowed, why := run.Policy(policy); !allowed {
		return runjson.Object{"name": SandboxCheckName, "status": "ok", "saw": "skipped: Code Mode is off (" + why + ")", "fix": nil}
	}
	if euid == 0 || os.Getuid() == 0 {
		return runjson.Object{"name": SandboxCheckName, "status": "warn", "saw": "not checked as root: Code Mode runs as each account itself",
			"fix": "frostline doctor   (as your own account, without sudo)"}
	}
	who := strconv.Itoa(os.Getuid())
	if me, err := user.Current(); err == nil {
		who = me.Username
	}
	state, err := run.StateDir()
	if err != nil {
		return runjson.Object{"name": SandboxCheckName, "status": "fail", "saw": "the contained worker did not start as " + who + ": " + err.Error(),
			"fix": "frostline report --out /tmp   (attach the bundle to an issue)"}
	}
	r := &Runner{Kit: kit, checked: run.NewChecked(run.NewCheck(kit, nil))}
	env := &run.Env{Exec: &run.Exec{Front: sandboxNoDevice}, State: state, Kit: kit, Front: self, Checked: r.checked,
		DevicesUp: func() int { return 1 }, Take: r.take, Policy: policy}
	return sandboxRow(run.Run(ctx, env, sandboxRequest()), who, landlockABI)
}

// landlockABI is the running kernel's Landlock ABI version, 0 when Landlock is missing or disabled.
func landlockABI() int {
	abi, _, errno := unix.Syscall(unix.SYS_LANDLOCK_CREATE_RULESET, 0, 0, unix.LANDLOCK_CREATE_RULESET_VERSION)
	if errno != 0 {
		return 0
	}
	return int(abi)
}
