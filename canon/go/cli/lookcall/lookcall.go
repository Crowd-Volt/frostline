// Package lookcall is what the looks that work on the caller's side share (`look --compare`, `look --audit`): they run ordinary looks
// of the same call and work on what those write, so the core opens no caller path and answers nothing new.
package lookcall

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"maps"
	"strconv"
	"strings"

	"frostline/domain/nextstep"
	"frostline/schema"
)

// NoScreen is the class of a failure to get the screen, or to write what was made of it.
const NoScreen = "publication"

const usageKind = "usage"

// Front is what such a look needs from the command that runs it.
type Front struct {
	// Look runs one look with args, writing to stdout and stderr, and returns its exit code.
	Look func(ctx context.Context, args schema.RawArgs, stdout, stderr io.Writer) int
	// Refuse writes an error the way every command does and returns code.
	Refuse func(kind, message string, next nextstep.Said, code int) int
	// Call runs one frostline command as the caller, on device (none when ""), and is its exit code and the last line it printed. Its
	// progress goes to progress (the terminal when nil).
	Call   func(ctx context.Context, device string, args []string, progress io.Writer) (code int, last []byte)
	Stdout io.Writer
	Stderr io.Writer
	Home   string
	Device string // the one of the call: a next step names it
	JSON   bool
	Root   bool // the command runs as root
}

// Failure ends a call that has no result to report. One with no Kind was interrupted: there is nothing to say.
type Failure struct {
	Kind, Message string
	Next          nextstep.Step
	said          nextstep.Said // the next step of a look that failed, as the core wrote it
	Code          int
}

// Usage is a failure of the call's own words.
func Usage(next nextstep.Step, message string) *Failure {
	return &Failure{Kind: usageKind, Message: message, Next: next, Code: 2}
}

// End reports a failure and returns its exit code.
func (f *Failure) End(front *Front) int {
	if f.Kind == "" {
		return f.Code
	}
	said := f.said
	if said.IsZero() {
		said = f.Next.Said(front.Device)
	}
	return front.Refuse(f.Kind, f.Message, said, f.Code)
}

// Look runs one look of the same call with the arguments in own taken out and those of set put in, and returns what it wrote to stdout.
func Look(ctx context.Context, front *Front, args schema.RawArgs, own []string, set *schema.LookArgs) ([]byte, *Failure) {
	plain := maps.Clone(args)
	for _, name := range own {
		delete(plain, name)
	}
	given, err := json.Marshal(set) // only what set names: its fields are omitempty
	if err == nil {
		err = json.Unmarshal(given, &plain)
	}
	if err != nil {
		return nil, Usage(nextstep.Help("look"), "invalid look arguments: "+err.Error())
	}
	var stdout, stderr bytes.Buffer
	code := front.Look(ctx, plain, &stdout, &stderr)
	switch {
	case code == 130:
		return nil, &Failure{Code: code}
	case code == 0 && stdout.Len() > 0:
		return stdout.Bytes(), nil
	}
	return nil, lookFailure(code, stdout.Bytes(), stderr.Bytes())
}

// OtherReads names the arguments of a look that ask for something a look on the caller's side does not give.
func OtherReads(a *schema.LookArgs) string {
	on := func(v *bool) bool { return v != nil && *v }
	var given []string
	for _, c := range []struct {
		flag string
		set  bool
	}{
		{"--out", a.Out != nil}, {"--scale", a.Scale != nil}, {"--image", on(a.Image)}, {"--zoom", a.Zoom != nil},
		{"--only", a.Only != nil}, {"--raw", on(a.Raw)}, {"--diff", on(a.Diff)}, {"--all-labels", on(a.AllLabels)},
		{"--labels", a.Labels != nil && *a.Labels != defaultLabels},
	} {
		if c.set {
			given = append(given, c.flag)
		}
	}
	return strings.Join(given, ", ")
}

// defaultLabels is the grammar's own --labels value, which the parser fills in for a look that names none.
const defaultLabels = 50

// lookFailure keeps the look's own error, class and exit code.
func lookFailure(code int, stdout, stderr []byte) *Failure {
	var answer struct {
		Error   string `json:"error"`
		Message string `json:"message"`
		nextstep.Said
	}
	last := bytes.TrimSpace(stdout)
	if index := bytes.LastIndexByte(last, '\n'); index != -1 {
		last = last[index+1:]
	}
	if code != 0 && json.Unmarshal(last, &answer) == nil && answer.Error != "" {
		return &Failure{Kind: answer.Error, Message: answer.Message, Next: nextstep.Frostline("status"), said: answer.Said, Code: code}
	}
	message := strings.TrimPrefix(strings.TrimSpace(string(stderr)), "frostline: ")
	if code == 0 {
		code, message = 125, "the service returned no screen"
	} else if message == "" {
		message = "the look failed with exit " + strconv.Itoa(code)
	}
	return &Failure{Kind: NoScreen, Message: message, Next: nextstep.Frostline("status"), Code: code}
}
