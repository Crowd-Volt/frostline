package lforward

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// Environ is the environment of a front that this one starts for a forward through a context: no marker of ours but the config folder.
func Environ(confDir string) []string {
	return append(slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+confDir)
}

// Detached starts the front with WORDS as the detached daemon of one forward, in its own session so the terminal's Ctrl-C and
// hang-up do not reach it; `net forward --end` ends it. Its output goes to the forward's log file.
func Detached(executable string, words, environ []string) Launch {
	return func(log *os.File) (*Child, error) {
		cmd := exec.Command(executable, words...) //nolint:noctx,gosec // G204: this front, with the JSON of one forward; detached, it outlives this command and `net forward --end` ends it
		cmd.Env = environ
		cmd.Stdout, cmd.Stderr = log, log
		cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := cmd.Start(); err != nil {
			return nil, fmt.Errorf("start the forward daemon: %w", err)
		}
		gone := make(chan struct{})
		go func() { _ = cmd.Wait(); close(gone) }()
		return &Child{Exited: gone, Stop: func() { _ = cmd.Process.Signal(syscall.SIGTERM) }}, nil
	}
}

// BoxEnd runs `frostline --context C [--device D] _forward-agent ...` (this front), or the box's own front without a context, and
// carries the frames on its standard streams. Its text outside the frames is kept so a refused token can be told from a dropped line.
func BoxEnd(executable string, words, environ []string, device string) Dialer {
	return func(_ context.Context, spec Spec) (*Channel, error) {
		argv := slices.Clone(words)
		if device != "" {
			argv = append(argv, "--device", device)
		}
		argv = append(argv, "_forward-agent", "--id", spec.ID, "--port", strconv.Itoa(spec.Port))
		if spec.Name != "" {
			argv = append(argv, "--name", spec.Name)
		}
		if spec.Localhost {
			argv = append(argv, "--localhost")
		}
		toBoxR, toBoxW, err := os.Pipe()
		if err != nil {
			return nil, fmt.Errorf("pipe: %w", err)
		}
		fromBoxR, fromBoxW, err := os.Pipe()
		if err != nil {
			_ = toBoxR.Close()
			_ = toBoxW.Close()
			return nil, fmt.Errorf("pipe: %w", err)
		}
		tail := &textTail{}
		cmd := exec.Command(executable, argv...) //nolint:noctx,gosec // G204: this front, with the words of one forward; the session ends it (BYE, then Kill after the grace)
		cmd.Env = environ
		cmd.Stdin, cmd.Stdout, cmd.Stderr = toBoxR, fromBoxW, tail
		startErr := cmd.Start()
		_ = toBoxR.Close() // the child holds its ends now
		_ = fromBoxW.Close()
		if startErr != nil {
			_ = toBoxW.Close()
			_ = fromBoxR.Close()
			return nil, fmt.Errorf("start the box end: %w", startErr)
		}
		exited := make(chan struct{})
		go func() { _ = cmd.Wait(); close(exited) }()
		return &Channel{
			In: toBoxW, Out: fromBoxR,
			Kill: func() {
				_ = cmd.Process.Kill()
				_ = toBoxW.Close()
				_ = fromBoxR.Close()
			},
			Wait: func() { <-exited },
			Exit: func() int {
				select {
				case <-exited:
					return cmd.ProcessState.ExitCode()
				case <-time.After(2 * time.Second):
					return -1
				}
			},
			Stderr: func() string {
				select {
				case <-exited:
				case <-time.After(2 * time.Second):
				}
				return tail.String()
			},
		}, nil
	}
}

// textTail keeps the last few KiB of a child's standard error.
type textTail struct {
	text []byte
	mu   sync.Mutex
}

const textTailMax = 8 << 10

func (t *textTail) Write(p []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.text = append(t.text, p...)
	if len(t.text) > textTailMax {
		t.text = t.text[len(t.text)-textTailMax:]
	}
	return len(p), nil
}

func (t *textTail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return string(t.text)
}
