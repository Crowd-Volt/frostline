package archtest

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/observe"
)

// answerLines says, for each line, the words a shell reads in it and then lineEnd. (`eval` ends at once at a quote that is never closed.)
const (
	lineEnd     = "the-end-of-the-line"
	answerLines = `while IFS= read -r line; do eval "printf '%s\0' $line"; printf '` + lineEnd + `\0'; done`
)

// shell is a running shell with answerLines. It stands in an empty folder and finds no program.
type shell struct {
	cmd *exec.Cmd
	in  io.WriteCloser
	out *bufio.Reader
}

func startShell(ctx context.Context, name, dir string) (*shell, error) {
	path, err := exec.LookPath(name)
	if err != nil {
		return nil, err //nolint:wrapcheck // the test asks for exec.ErrNotFound
	}
	cmd := exec.CommandContext(ctx, path, "-c", answerLines) //nolint:gosec // one of the three names below
	cmd.Dir, cmd.Env = dir, []string{"HOME=" + dir, "PATH=" + dir, "LC_ALL=C.UTF-8"}
	in, err := cmd.StdinPipe()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	return &shell{cmd: cmd, in: in, out: bufio.NewReader(out)}, nil
}

func (s *shell) stop() {
	_ = s.in.Close()
	_ = s.cmd.Process.Kill()
	_ = s.cmd.Wait()
}

// words are what the shell reads in a line.
func (s *shell) words(line string) ([]string, error) {
	stuck := time.AfterFunc(time.Minute, func() { _ = s.cmd.Process.Kill() })
	defer stuck.Stop()
	if _, err := io.WriteString(s.in, line+"\n"); err != nil {
		return nil, fmt.Errorf("the shell is gone: %w", err)
	}
	var words []string
	for {
		word, err := s.out.ReadString(0)
		if err != nil {
			return words, fmt.Errorf("the shell ended: %w", err)
		}
		if word = strings.TrimSuffix(word, "\x00"); word == lineEnd {
			return words, nil
		}
		words = append(words, word)
	}
}

// Every shell reads back the one word that was meant. The seeds are texts as they stand on an app's screen, in an app's name or in a path;
// they run with the ordinary tests, and the fuzz step goes on from them.
func FuzzShellQuoteIsOneWordInAShell(f *testing.F) {
	for _, text := range []string{
		"Save", "Sign in", "", "#12", "~", "*", "a&b", "x;touch ran", "$(touch ran)", "`touch ran`", "Pay $5", "$HOME", "Don't Allow", "Don\u2019t Allow",
		`say "hi"`, `back\slash`, `x' ; touch ran; '`, `'`, "Gr\u00f6\u00dfe", "\u8a2d\u5b9a", "a b", "two\nlines", "tab\there", "\x1b[31mred", "it's\x1b\\",
		"\u009b1m", "!!", "{a,b}", "x=1", "a\xffb", "\n' ;", `\n`,
	} {
		f.Add(text)
	}
	ctx, dir, running := f.Context(), f.TempDir(), map[string]*shell{}
	f.Cleanup(func() {
		for _, s := range running {
			s.stop()
		}
	})
	f.Fuzz(func(t *testing.T, text string) {
		if strings.Contains(text, "\x00") || len(text) > 100 {
			return // no word of a shell can hold the one; the other only costs time, each character being written by itself
		}
		written := observe.ShellQuote(text)
		if strings.ContainsAny(written, "\n\r") {
			t.Fatalf("%q is written on more than one line: %q", text, written)
		}
		for _, name := range []string{"bash", "dash", "zsh"} {
			if running[name] == nil {
				s, err := startShell(ctx, name, dir)
				if errors.Is(err, exec.ErrNotFound) && name != "bash" {
					continue // not on every machine
				}
				if err != nil {
					t.Fatal(err)
				}
				running[name] = s
			}
			want := text
			if form, found := strings.CutPrefix(written, "$'"); found && name == "dash" { // a plain sh does not know this form: it reads its letters
				want = "$" + strings.TrimSuffix(form, "'")
			}
			if got, err := running[name].words(written); err != nil || !slices.Equal(got, []string{want}) {
				running[name].stop()
				delete(running, name)
				t.Errorf("%s reads %s as %q, want %q (%v)", name, written, got, want, err)
			}
		}
	})
}
