package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/ports"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Tools runs the kit's own Python tools that analyse a box or a run and print a document (the setup status, the doctor): each one
// process, started here and nowhere else, with the kit's tool named by path and no caller's word on its command line.
type Tools struct {
	// Work makes the private folder the doctor writes in.
	Work ports.Workspace
	// Kit is the installed kit's folder.
	Kit string
	// Python runs the tools (default /usr/bin/python3).
	Python string
}

const (
	setupTimeout  = 120 * time.Second
	doctorTimeout = 300 * time.Second
	toolFileLimit = 1 << 20
	doctorLimit   = 8 << 20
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

// Doctor runs the kit's doctor over the run folder runDir (a run of the box) and returns the doctor.json it wrote; nil for none.
func (t Tools) Doctor(ctx context.Context, runDir string) []byte {
	tool := filepath.Join(t.Kit, "stack", "tools", "frostline_doctor.py")
	if _, err := os.Stat(tool); err != nil {
		return nil
	}
	if t.Work == nil {
		return nil
	}
	work, err := t.Work.Scratch(ports.ScratchReport)
	if err != nil {
		return nil
	}
	defer func() { _ = os.RemoveAll(work) }()
	ctx, cancel := context.WithTimeout(ctx, doctorTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, t.python(), "-B", tool, runDir, "-o", work) //nolint:gosec // the kit's own tool over a run folder of the box
	cmd.Env = append(os.Environ(), "OS_ACTIVITY_MODE=disable")
	cmd.Stdout, cmd.Stderr = io.Discard, io.Discard
	_ = cmd.Run()
	raw, err := readBounded(filepath.Join(work, "doctor.json"), doctorLimit)
	if err != nil {
		return nil
	}
	return raw
}

// readBounded reads a regular file, never through a final link, of at most limit bytes.
func readBounded(path string, limit int64) ([]byte, error) {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", filepath.Base(path), err)
	}
	file := os.NewFile(uintptr(fd), path)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return nil, errors.New("not a regular file")
	}
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil || int64(len(data)) > limit {
		return nil, errors.New("unreadable or too big")
	}
	return data, nil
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
