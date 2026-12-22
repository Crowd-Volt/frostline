// Package lookaudit is `frostline look --audit`: the accessibility faults a program can see on the screen that is there now. It runs on
// the caller's side, on three looks of the same call: --all-labels (what a sheet does not cover), --raw (the tree) and --out - --scale
// native (the pixels, for contrast), and changes nothing on the device. It finds controls with no name, names that are no words, small
// touch targets, weak contrast, controls hidden from VoiceOver and controls of the same name. It cannot see cut-off text, text that does not grow, or a view that takes taps and
// does not say it is a button: the tree does not tell those.
package lookaudit

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"

	"frostline/cli/lookcall"
	"frostline/cli/lookdiff"
	"frostline/domain/observe"
	"frostline/schema"
)

const helpNext = "frostline help look"

// Handles lists the arguments of look an audit consumes.
func Handles() []string { return []string{"audit"} }

type report struct {
	// Unchecked says why a part of the screen was not checked; an audit with one does not pass.
	Unchecked string    `json:"unchecked,omitempty"`
	next      string    // what to do about it
	Findings  []Finding `json:"findings"`
	Controls  int       `json:"controls"`
	Errors    int       `json:"errors"`
	Warnings  int       `json:"warnings"`
	Infos     int       `json:"infos"`
}

// Run audits the screen, writes the reply and returns the exit code: 1 (an expectation that failed) when a finding is an error, and when a part of the screen
// could not be checked: a pass says the screen was looked at.
func Run(ctx context.Context, args schema.RawArgs, front *lookcall.Front) int {
	result, problem := audit(ctx, args, front)
	if problem != nil {
		return problem.End(front)
	}
	if front.JSON {
		return writeJSON(front, &result)
	}
	return write(front, &result)
}

func audit(ctx context.Context, args schema.RawArgs, front *lookcall.Front) (result report, _ *lookcall.Failure) {
	if problem := refuse(args); problem != nil {
		return result, problem
	}
	yes, toStdout, native := true, "-", "native"
	// The default look comes first: a slow part of the app that it met is left out of the tree too, and only the tree says so.
	reply, problem := lookcall.Look(ctx, front, args, Handles(), &schema.LookArgs{AllLabels: &yes})
	if problem != nil {
		return result, problem
	}
	var seen labels
	if err := json.Unmarshal(reply, &seen); err != nil {
		return result, &lookcall.Failure{Kind: lookcall.NoScreen, Message: "the look cannot be read: " + err.Error(), Next: "frostline look --all-labels --json", Code: 125}
	}
	reply, problem = lookcall.Look(ctx, front, args, Handles(), &schema.LookArgs{Raw: &yes})
	if problem != nil {
		return result, problem
	}
	var read tree
	if err := json.Unmarshal(reply, &read); err != nil || read.Screen[0] <= 0 || read.Screen[1] <= 0 {
		return result, &lookcall.Failure{Kind: lookcall.NoScreen, Message: "the accessibility tree cannot be read", Next: "frostline look --raw --json", Code: 125}
	}
	data, problem := lookcall.Look(ctx, front, args, Handles(), &schema.LookArgs{Out: &toStdout, Scale: &native})
	if problem != nil {
		return result, problem
	}
	picture, err := lookdiff.DecodePNG(data)
	if err != nil {
		return result, &lookcall.Failure{Kind: lookcall.NoScreen, Message: fmt.Sprintf("the screen's PNG cannot be read (%d bytes): %v", len(data), err),
			Next: "frostline look --out PATH --scale native", Code: 125}
	}
	checked := newScreen(&read, &seen, picture)
	result = report{Findings: checked.audit(), Controls: len(checked.controls)}
	result.Unchecked, result.next = read.unchecked()
	for i := range result.Findings {
		switch result.Findings[i].Severity {
		case isError:
			result.Errors++
		case isWarning:
			result.Warnings++
		default:
			result.Infos++
		}
	}
	return result, nil
}

// refuse says no to an argument an audit cannot honour.
func refuse(args schema.RawArgs) *lookcall.Failure {
	var typed schema.LookArgs
	data, err := json.Marshal(args)
	if err == nil {
		err = json.Unmarshal(data, &typed)
	}
	if err != nil {
		return lookcall.Usage(helpNext, "invalid look arguments: "+err.Error())
	}
	given := lookcall.OtherReads(&typed)
	if typed.Compare != nil || typed.DiffOut != nil || typed.Tolerance != nil || typed.Threshold != nil || typed.Mask != nil || typed.MaskLabel != nil {
		given = strings.TrimPrefix(given+", --compare and its options", ", ")
	}
	if given != "" {
		return lookcall.Usage(helpNext, "look --audit reads the tree and the pixels itself: leave out "+given)
	}
	return nil
}

func isSet(flag json.RawMessage) bool {
	return !slices.Contains([]string{"", "null", "false", "0"}, string(flag))
}

// unchecked says why a part of the screen is not in the tree, and what to do.
func (t *tree) unchecked() (why, next string) {
	switch {
	case isSet(t.Truncated):
		return "the screen has more elements than one read keeps, so a part of it was not checked", "close or shorten the long list, then run frostline look --audit again"
	case isSet(t.Skipped) || isSet(t.OutOfTime):
		// the observer leaves a slow part out for 30 seconds (TREE_AX_SLOW_RETRY_S)
		return "a part of the app answered too slowly and was not checked", "wait 30 seconds, then run frostline look --audit again"
	}
	return "", ""
}

func (r *report) code() int {
	if r.Errors > 0 || r.Unchecked != "" {
		return 1
	}
	return 0
}

// summary is the count in words: "1 error, 2 warnings".
func (r *report) summary() string {
	var parts []string
	for _, c := range []struct {
		one string
		n   int
	}{{"error", r.Errors}, {"warning", r.Warnings}, {"note", r.Infos}} {
		switch {
		case c.n == 1:
			parts = append(parts, "1 "+c.one)
		case c.n > 1:
			parts = append(parts, fmt.Sprintf("%d %ss", c.n, c.one))
		}
	}
	if parts == nil {
		return "nothing found"
	}
	return strings.Join(parts, ", ")
}

const fixNext = "fix the errors in the app, then run frostline look --audit again"

func write(front *lookcall.Front, r *report) int {
	mark := "✓"
	if r.code() != 0 {
		mark = "✗"
	}
	var out strings.Builder
	fmt.Fprintf(&out, "%s %s (%d controls checked for labels, touch targets and contrast)\n", mark, r.summary(), r.Controls)
	var fixes []string
	for i := range r.Findings {
		f := &r.Findings[i]
		more := ""
		if len(f.Also) > 0 {
			more = fmt.Sprintf(" (and %d more)", len(f.Also))
		}
		name := ""
		if f.Label != "" {
			name = " " + observe.TerminalText(fmt.Sprintf("%q", f.Label))
		}
		fmt.Fprintf(&out, "  %-8s %-18s %s%s at %s,%s%s: %s\n", f.Severity, f.Rule, f.Role, name, number(f.Frame[0]), number(f.Frame[1]), more, observe.TerminalText(f.Message))
		if fix := fmt.Sprintf("  %-18s %s\n", f.Rule, f.Fix); !slices.Contains(fixes, fix) {
			fixes = append(fixes, fix)
		}
	}
	if fixes != nil {
		out.WriteString("How to fix:\n" + strings.Join(fixes, ""))
	}
	if r.Unchecked != "" {
		fmt.Fprintf(&out, "Not all was checked: %s.\n  %s\n", r.Unchecked, r.next)
	}
	if _, err := fmt.Fprint(front.Stdout, out.String()); err != nil {
		_, _ = fmt.Fprintln(front.Stderr, "frostline:", err)
		return 125
	}
	return r.code()
}

func writeJSON(front *lookcall.Front, r *report) int {
	reply := struct {
		Audit   *report `json:"audit"`
		Command string  `json:"cmd"`
		Error   string  `json:"error,omitempty"`
		Message string  `json:"message,omitempty"`
		Next    string  `json:"next,omitempty"`
		Exit    int     `json:"exit,omitempty"`
		OK      bool    `json:"ok"`
	}{Audit: r, Command: "look", Exit: r.code(), OK: r.code() == 0}
	if r.Findings == nil {
		r.Findings = []Finding{}
	}
	if !reply.OK {
		reply.Error, reply.Message, reply.Next = "expectation", "the audit found "+r.summary(), fixNext // the class of a failed `expect`
		if r.Unchecked != "" {
			reply.Message = r.Unchecked
			if len(r.Findings) > 0 {
				reply.Message += "; in the rest the audit found " + r.summary()
			}
			reply.Next = r.next
		}
	}
	encoder := json.NewEncoder(front.Stdout)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(reply); err != nil {
		_, _ = fmt.Fprintln(front.Stderr, "frostline:", err)
		return 125
	}
	return r.code()
}
