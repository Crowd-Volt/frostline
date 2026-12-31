package coderun

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/cli/rn"
	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/domain/nextstep"
)

const (
	projectWaitDelay = 2 * time.Second // a keeper that holds the pipe open does not hold the answer
	projectOutput    = 256 << 10
)

// Projects is how a run opens a project for d.up({project: DIR}). `frostline rn` refuses every call that a script makes, and it stays so: the
// caller of the run, an MCP server or a shell of the account itself, has its own front run `rn up` in the folder. The script chooses
// the folder, the app and a port, nothing else. The command opens what is ready: a Metro that runs and an Expo Go that is added
// (rn.RunningMetroFlag); it starts no program of the project, which a script could have written.
type Projects struct {
	Folders *codemode.Folders // the folders an agent's tools read from
	Environ []string          // the caller's environment, with its session and without the marks of a script's call
	Own     bool              // a person's own shell, which names any folder: Folders is not asked
}

// open runs `frostline rn up` in folder with this front (self), says over the caller's environment, and answers its record.
func (p *Projects) open(ctx context.Context, self, device, folder string, words, says []string) runjson.Object {
	refuse := func(kind, message string, step nextstep.Step) runjson.Object {
		out := runjson.Object{"ok": false, "error": kind, "message": message}
		said := step.Said("")
		for key, text := range map[string]string{"next": said.Next, "hint": said.Hint} {
			if text != "" {
				out[key] = text
			}
		}
		return out
	}
	dir, err := filepath.Abs(folder)
	if !p.Own {
		resolved, _, refused := p.Folders.Resolve(folder)
		if refused != nil {
			return refuse("file-outside", "d.up({project}) refused: "+refused.Message, refused.Step)
		}
		dir = resolved
	}
	if info, serr := os.Stat(dir); err != nil || serr != nil || !info.IsDir() {
		return refuse("usage", fmt.Sprintf("project is the folder of an Expo or React Native project, and %.200s is none", folder), nextstep.Step{})
	}
	argv := []string{}
	if device != "" {
		argv = append(argv, "--device", device)
	}
	argv = append(append(append(argv, "rn", "up"), words...), rn.RunningMetroFlag, "--json")
	cmd := exec.CommandContext(ctx, self, argv...)                           // #nosec G204 -- this front; the broker checked the words
	cmd.Cancel = func() error { return cmd.Process.Signal(syscall.SIGTERM) } // as a person's Ctrl-C: rn up ends what it started
	cmd.Dir, cmd.WaitDelay = dir, projectWaitDelay
	cmd.Env = append(slices.DeleteFunc(slices.Clone(p.Environ), func(entry string) bool { return strings.HasPrefix(entry, "PWD=") }), append(says, "PWD="+dir)...)
	var out, errs limited
	cmd.Stdout, cmd.Stderr = &out, &errs
	runErr := cmd.Run()
	if errors.Is(runErr, exec.ErrWaitDelay) {
		runErr = nil // it ended; the keeper it started still holds the pipe
	}
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	if answer, isObject := runjson.DecodeObject(lines[len(lines)-1]); isObject {
		if runErr != nil {
			answer["ok"] = false
		}
		if hint := runjson.Text(answer["hint"]); hint != "" { // a script reads no path of the machine, and a hint with one would be left out
			answer["hint"] = strings.ReplaceAll(hint, ", "+dir, "")
		}
		return answer
	}
	text := strings.TrimSpace(errs.String())
	if text == "" {
		text = fmt.Sprintf("frostline rn up printed no result (%v)", runErr)
	}
	return refuse("cli", text[:min(len(text), 400)], nextstep.Help("rn"))
}

// limited keeps the first projectOutput bytes of what a command prints and takes the rest without a word.
type limited struct{ bytes.Buffer }

func (l *limited) Write(p []byte) (int, error) {
	if room := projectOutput - l.Len(); room > 0 {
		_, _ = l.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}
