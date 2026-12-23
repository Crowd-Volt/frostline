package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"frostline/ports"
)

// Tools runs the kit's own Python tools that analyse a box and print a document (the setup status): each one process, started here
// and nowhere else, with the kit's tool named by path and no caller's word on its command line.
type Tools struct {
	// Kit is the installed kit's folder.
	Kit string
	// Python runs the tools (default /usr/bin/python3).
	Python string
}

const (
	setupTimeout = 120 * time.Second
	// releaseStableTimeout bounds the kit's stable-root release: each umount it runs is bounded at 30 s.
	releaseStableTimeout = 120 * time.Second
	toolFileLimit        = 1 << 20
)

func (t Tools) python() string {
	if t.Python != "" {
		return t.Python
	}
	return "/usr/bin/python3"
}

func facts(v any) []byte {
	b, err := json.Marshal(v)
	if err != nil {
		return []byte("{}")
	}
	return b
}

// SetupStatus is the kit's `setup --status --json`, or the reason it gave none, as a JSON object.
func (t Tools) SetupStatus(ctx context.Context) []byte {
	tool := filepath.Join(t.Kit, "stack", "tools", "frostline_setup.py")
	if _, err := os.Stat(tool); err != nil {
		return facts(map[string]string{"error": "no frostline_setup.py"})
	}
	ctx, cancel := context.WithTimeout(ctx, setupTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, t.python(), "-B", tool, "--status", "--json") //nolint:gosec // the kit's own tool
	cmd.Env = append(os.Environ(), "OS_ACTIVITY_MODE=disable")
	var out, errOut bytes.Buffer
	cmd.Stdout, cmd.Stderr = &capped{w: &out, left: toolFileLimit}, &capped{w: &errOut, left: 4096}
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			tail := errOut.String()
			return facts(map[string]string{"error": "setup --status exited " + strconv.Itoa(exit.ExitCode()), "stderr": tail[max(0, len(tail)-1000):]})
		}
		return facts(map[string]string{"error": err.Error()})
	}
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	last := lines[len(lines)-1]
	var doc json.RawMessage
	if strings.TrimSpace(last) == "" || json.Unmarshal([]byte(last), &doc) != nil {
		return facts(map[string]string{})
	}
	return doc
}

// capped keeps the first left bytes written to it and drops the rest.
type capped struct {
	w    *bytes.Buffer
	left int
}

func (l *capped) Write(p []byte) (int, error) {
	n := len(p)
	if l.left > 0 {
		keep := p[:min(len(p), l.left)]
		l.w.Write(keep)
		l.left -= len(keep)
	}
	return n, nil
}

// tailOf keeps the last toolFileLimit bytes written to it (the stable-root release's answer is its last line).
type tailOf struct{ b []byte }

func (l *tailOf) Write(p []byte) (int, error) {
	l.b = append(l.b, p...)
	if over := len(l.b) - toolFileLimit; over > 0 {
		l.b = append(l.b[:0], l.b[over:]...)
	}
	return len(p), nil
}

func (l *tailOf) String() string { return string(l.b) }

// unmountTimeout bounds the kit mount helper's umount (frostline_shutdown.release_dead_mounts).
const unmountTimeout = 30 * time.Second

// Unmount runs the kit mount helper's umount of target (frostline_mount.py umount TARGET), which checks the path again and
// detaches the mount with everything below it. Its exit is not read: the stop's mount census says what is left.
func (t Tools) Unmount(ctx context.Context, target string) error {
	ctx, cancel := context.WithTimeout(ctx, unmountTimeout)
	defer cancel()
	tool := filepath.Join(t.Kit, "stack", "tools", "frostline_mount.py")
	cmd := exec.CommandContext(ctx, t.python(), "-B", tool, "umount", target) //nolint:gosec // the kit's own helper; it checks the path itself
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			return nil
		}
		return fmt.Errorf("the mount helper: %w", err)
	}
	return nil
}

// ReleaseStable runs the kit's release of the shared stable roots no launch uses (frostline_views.py --release-stable, the step a
// kit update runs too, so there is one implementation) and answers the targets it released. It is best effort, as the deleted
// frostline_core._release_stale_stable_roots was: any failure answers none.
func (t Tools) ReleaseStable(ctx context.Context) json.RawMessage {
	ctx, cancel := context.WithTimeout(ctx, releaseStableTimeout)
	defer cancel()
	tool := filepath.Join(t.Kit, "stack", "tools", "frostline_views.py")
	cmd := exec.CommandContext(ctx, t.python(), "-B", tool, "--release-stable") //nolint:gosec // the kit's own tool
	var out tailOf
	cmd.Stdout, cmd.Stderr, cmd.WaitDelay = &out, io.Discard, 5*time.Second
	var doc struct {
		Released []struct {
			Target string `json:"target"`
		} `json:"released"`
	}
	freed := []string{}
	if cmd.Run() == nil && json.Unmarshal([]byte(out.String()), &doc) == nil {
		for _, r := range doc.Released {
			freed = append(freed, r.Target)
		}
	}
	return facts(freed)
}

// StopHelpers are the kit's own helpers a stop runs (hostfacts.StopHelpers): the mount helper, the stable-root release and the warm
// pool's refill launch, from the installed kit.
type StopHelpers struct {
	CLI *Runner
	Kit string
}

// StopKit is the stop's helpers of the installed kit at kit, its refills started through cli.
func StopKit(kit string, cli *Runner) StopHelpers { return StopHelpers{Kit: kit, CLI: cli} }

// Unmount is the kit mount helper's umount (Tools.Unmount).
func (h StopHelpers) Unmount(ctx context.Context, target string) error {
	return Tools{Kit: h.Kit}.Unmount(ctx, target)
}

// ReleaseStable is the kit's release of the stable roots no launch uses (Tools.ReleaseStable).
func (h StopHelpers) ReleaseStable(ctx context.Context) json.RawMessage {
	return Tools{Kit: h.Kit}.ReleaseStable(ctx)
}

// StartRefill starts the warm pool's refill (Runner.StartRefill).
func (h StopHelpers) StartRefill(ctx context.Context, as ports.RunAs, token string) {
	h.CLI.StartRefill(ctx, as.Device, token, as.Env)
}

// KitHome is the installed kit's folder.
func (h StopHelpers) KitHome() string { return h.Kit }

// ConditionsUnit is the command line a device's conditions unit runs, less its last two words (keep or release, and the folder): the
// launcher's `enter`, which starts the kit's conditions tool in the account's device namespace.
func ConditionsUnit(kit string) []string {
	tools := filepath.Join(kit, "stack", "tools")
	return []string{filepath.Join(tools, "frostline_launch.py"), "enter", "--", "/usr/bin/python3", "-B", filepath.Join(tools, "frostline_conditions.py")}
}
