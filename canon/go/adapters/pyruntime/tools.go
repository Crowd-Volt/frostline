package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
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
	setupTimeout  = 120 * time.Second
	toolFileLimit = 1 << 20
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

// StopHelpers are the kit's own helpers a stop runs (hostfacts.StopHelpers): the mount helper and the warm pool's refill launch,
// from the installed kit.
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

// StartRefill starts the warm pool's refill (Runner.StartRefill).
func (h StopHelpers) StartRefill(ctx context.Context, as ports.RunAs, token string) {
	h.CLI.StartRefill(ctx, as.Device, token, as.Env)
}

// KitHome is the installed kit's folder.
func (h StopHelpers) KitHome() string { return h.Kit }
