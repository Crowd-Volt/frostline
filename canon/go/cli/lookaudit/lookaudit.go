// Package lookaudit is `frostline look --audit`: the accessibility faults a program can see on the screen that is there now. It runs on
// the caller's side, on ordinary looks of the same call: --all-labels (what a sheet does not cover), --raw (the tree) and, before and
// after them, --out - --scale native (the pixels, for contrast, and to know what moved meanwhile). It changes nothing on the device.
// It finds controls with no name, names that are no words, small touch targets, weak contrast, controls hidden from VoiceOver and
// controls of the same name, and says which it could not measure. It cannot see cut-off text, text that does not grow, or a view that
// takes taps and does not say it is a button: the tree does not tell those.
package lookaudit

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"

	"frostline/cli/lookcall"
	"frostline/cli/lookdiff"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/schema"
)

// Handles lists the arguments of look an audit consumes.
func Handles() []string { return []string{"audit"} }

type report struct {
	// Unchecked says why a part of the screen was not checked; an audit with one does not pass.
	Unchecked string        `json:"unchecked,omitempty"`
	next      nextstep.Step // what to do about it
	unseen    []Unmeasured
	Findings  []Finding `json:"findings"`
	// Unmeasured are the first of the texts and controls whose contrast or size could not be measured. They are no findings.
	Unmeasured []Unmeasured `json:"unmeasured,omitempty"`
	Controls   int          `json:"controls"`
	Texts      int          `json:"texts"` // texts and icons whose contrast matters
	Measured   int          `json:"texts_measured"`
	Errors     int          `json:"errors"`
	Warnings   int          `json:"warnings"`
	Infos      int          `json:"infos"`
}

// Run audits the screen, writes the reply and returns the exit code: 1 (an expectation that failed) when a finding is an error, and
// when a part of the screen could not be read: a pass says the screen was looked at. A contrast that cannot be measured is said, and
// is no failure.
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
	checked, problem := still(ctx, args, front)
	if problem != nil {
		return result, problem
	}
	result = report{Findings: checked.audit(), Controls: len(checked.controls), Unchecked: checked.unread, next: checked.next}
	result.Texts, result.Measured = checked.texts, checked.texts-checked.textsUnseen
	result.unseen, result.Unmeasured = checked.unseen, checked.unseen[:min(len(checked.unseen), listed)]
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

const (
	rounds = 3  // reads of a screen that moves, at most
	listed = 10 // unmeasured elements in the reply: enough to go and look, not a second tree
)

// take takes the picture at the screen's own scale.
func take(ctx context.Context, args schema.RawArgs, front *lookcall.Front) (*lookdiff.Image, *lookcall.Failure) {
	toStdout, native := "-", "native"
	data, problem := lookcall.Look(ctx, front, args, Handles(), &schema.LookArgs{Out: &toStdout, Scale: &native})
	if problem != nil {
		return nil, problem
	}
	picture, err := lookdiff.DecodePNG(data)
	if err != nil {
		return nil, &lookcall.Failure{Kind: lookcall.NoScreen, Message: fmt.Sprintf("the screen's PNG cannot be read (%d bytes): %v", len(data), err),
			Next: nextstep.Frostline("look", "--audit").Hint("again: the picture is taken anew"), Code: 125}
	}
	return picture, nil
}

// still reads the screen, and reads it again when it moved meanwhile: most movements are a push or a fade that ends.
func still(ctx context.Context, args schema.RawArgs, front *lookcall.Front) (*screen, *lookcall.Failure) {
	picture, problem := take(ctx, args, front)
	if problem != nil {
		return &screen{}, problem
	}
	checked, problem := read(ctx, args, front, picture, nil)
	for n := 1; problem == nil && n < rounds && checked.moving(); n++ {
		checked, problem = read(ctx, args, front, checked.picture, checked)
	}
	return checked, problem
}

// read is one round: what a person sees, the whole tree, and the picture after them. Both looks must have the whole screen: what only the
// first one missed would be taken for hidden from VoiceOver.
func read(ctx context.Context, args schema.RawArgs, front *lookcall.Front, before *lookdiff.Image, last *screen) (*screen, *lookcall.Failure) {
	yes := true
	reply, problem := lookcall.Look(ctx, front, args, Handles(), &schema.LookArgs{AllLabels: &yes})
	if problem != nil {
		return &screen{}, problem
	}
	var seen labels
	if err := json.Unmarshal(reply, &seen); err != nil {
		return &screen{}, &lookcall.Failure{Kind: lookcall.NoScreen, Message: "the look cannot be read: " + err.Error(), Next: nextstep.Frostline("look", "--all-labels", "--json"), Code: 125}
	}
	if reply, problem = lookcall.Look(ctx, front, args, Handles(), &schema.LookArgs{Raw: &yes}); problem != nil {
		return &screen{}, problem
	}
	var all tree
	if err := json.Unmarshal(reply, &all); err != nil || all.Screen[0] <= 0 || all.Screen[1] <= 0 {
		return &screen{}, &lookcall.Failure{Kind: lookcall.NoScreen, Message: "the accessibility tree cannot be read", Next: nextstep.Frostline("look", "--raw", "--json"), Code: 125}
	}
	after, problem := take(ctx, args, front)
	if problem != nil {
		return &screen{}, problem
	}
	s := newScreen(&all, &seen, before, after)
	s.last = last
	if s.unread, s.next = all.unchecked(); s.unread == "" && seen.Truncated {
		s.unread, s.next = notRead, auditAgain()
	}
	return s, nil
}

// refuse says no to an argument an audit cannot honour.
func refuse(args schema.RawArgs) *lookcall.Failure {
	var typed schema.LookArgs
	data, err := json.Marshal(args)
	if err == nil {
		err = json.Unmarshal(data, &typed)
	}
	if err != nil {
		return lookcall.Usage(nextstep.Help("look"), "invalid look arguments: "+err.Error())
	}
	given := lookcall.OtherReads(&typed)
	if typed.Compare != nil || typed.DiffOut != nil || typed.Tolerance != nil || typed.Threshold != nil || typed.Mask != nil || typed.MaskLabel != nil {
		given = strings.TrimPrefix(given+", --compare and its options", ", ")
	}
	if given != "" {
		return lookcall.Usage(nextstep.Help("look"), "look --audit reads the tree and the pixels itself: leave out "+given)
	}
	return nil
}

func isSet(flag json.RawMessage) bool {
	return !slices.Contains([]string{"", "null", "false", "0"}, string(flag))
}

const notRead = "a part of the app was not read, because it answered too slowly or there was no time for it, so it was not checked"

func auditAgain() nextstep.Step {
	return nextstep.Frostline("look", "--audit").Or(nextstep.Frostline("look")).Hint("a second audit may read it all; a plain look says which part is missing")
}

// unchecked says why a part of the screen is not in the tree, and what to do.
func (t *tree) unchecked() (why string, next nextstep.Step) {
	switch {
	case isSet(t.Truncated):
		return "the screen has more elements than one read keeps, so a part of it was not checked",
			nextstep.Frostline("look", "--audit").Hint("close or shorten the long list first")
	case isSet(t.Skipped) || isSet(t.OutOfTime) || t.Note != "":
		return notRead, auditAgain()
	}
	return "", nextstep.Step{}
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

func write(front *lookcall.Front, r *report) int {
	mark := "✓"
	if r.code() != 0 {
		mark = "✗"
	}
	var out strings.Builder
	scope := "labels, touch targets and contrast"
	if r.Measured < r.Texts {
		scope = fmt.Sprintf("labels and touch targets, and the contrast of %d of %d texts and icons", r.Measured, r.Texts)
	}
	fmt.Fprintf(&out, "%s %s (%d controls checked for %s)\n", mark, r.summary(), r.Controls, scope)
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
	for _, kind := range [][3]string{
		{isOverPicture, "Contrast not measured, over a picture or a gradient", "Look at it yourself."},
		{isUnseen, "Contrast not measured, nothing to see at its place", "Is it the colour of what is behind it?"},
		{isMoving, "Not measured, moving", "Audit again when the screen is still (frostline wait --still)."},
	} {
		if some := someOf(r.unseen, kind[0]); some != "" {
			fmt.Fprintf(&out, "%s: %s. %s\n", kind[1], some, kind[2])
		}
	}
	if r.Unchecked != "" {
		fmt.Fprintf(&out, "Not all was checked: %s.\n%s\n", r.Unchecked, strings.Join(r.next.Said(front.Device).Lines(), "\n"))
	}
	if _, err := fmt.Fprint(front.Stdout, out.String()); err != nil {
		_, _ = fmt.Fprintln(front.Stderr, "frostline:", err)
		return 125
	}
	return r.code()
}

// someOf names the first three that were not measured for this reason, and says how many more there are.
func someOf(unseen []Unmeasured, why string) string {
	const named = 3
	var names []string
	more := 0
	for i := range unseen {
		switch {
		case unseen[i].Why != why:
		case len(names) == named:
			more++
		default:
			names = append(names, observe.TerminalText(fmt.Sprintf("%q", unseen[i].Label)))
		}
	}
	some := strings.Join(names, ", ")
	if more > 0 {
		some = fmt.Sprintf("%s and %d more", some, more)
	}
	return some
}

func writeJSON(front *lookcall.Front, r *report) int {
	reply := struct {
		Audit   *report `json:"audit"`
		Command string  `json:"cmd"`
		Error   string  `json:"error,omitempty"`
		Message string  `json:"message,omitempty"`
		nextstep.Said
		Exit int  `json:"exit,omitempty"`
		OK   bool `json:"ok"`
	}{Audit: r, Command: "look", Exit: r.code(), OK: r.code() == 0}
	if r.Findings == nil {
		r.Findings = []Finding{}
	}
	if !reply.OK {
		reply.Error, reply.Message = "expectation", "the audit found "+r.summary() // the class of a failed `expect`
		next := nextstep.Frostline("look", "--audit").Hint("fix the errors in the app first")
		if r.Unchecked != "" {
			reply.Message = r.Unchecked
			if len(r.Findings) > 0 {
				reply.Message += "; in the rest the audit found " + r.summary()
			}
			next = r.next
		}
		reply.Said = next.Said(front.Device)
	}
	encoder := json.NewEncoder(front.Stdout)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(reply); err != nil {
		_, _ = fmt.Fprintln(front.Stderr, "frostline:", err)
		return 125
	}
	return r.code()
}
