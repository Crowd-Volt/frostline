package atline

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"path"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/linelook"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// Invoke runs one command of this same front and gives its JSON answer.
type Invoke func(ctx context.Context, args []string) []byte

// Problem is why a line cannot be looked at.
type Problem struct {
	Kind    string
	Message string
	Next    nextstep.Step
	Code    int
}

// Options are the words of the call.
type Options struct {
	File    string
	Tap     string
	Line    int
	Times   int
	Seconds float64
}

// Answer is what the command gives.
type Answer struct {
	Schema string `json:"schema"`
	Cmd    string `json:"cmd"`
	File   string `json:"file"`
	Hits   []Seen `json:"hits"`
	Line   int    `json:"line"`
	OK     bool   `json:"ok"`
}

// Seen is one time that the app came by.
type Seen struct {
	In      string           `json:"in"`
	Thread  string           `json:"thread"` // "main", or another's name
	Vars    []linelook.Value `json:"vars"`
	Callers []Step           `json:"callers"`
}

// Step is one function on the way there.
type Step struct {
	In   string `json:"in"`
	File string `json:"file,omitempty"`
	Line int    `json:"line,omitempty"`
}

const (
	lookFor     = 20 * time.Second // for the line, in everything the app was built from
	callersMost = 8
	waitDefault = 30.0
	waitMost    = 240.0
)

func usage(message string) *Problem {
	return &Problem{Kind: "usage", Message: message, Next: nextstep.Help("device at"), Code: 2}
}

// Asked says that these words are this command's, and not one of its own steps.
func Asked(tokens []string) bool {
	return len(tokens) >= 2 && tokens[0] == "device" && tokens[1] == "at" &&
		!slices.ContainsFunc(tokens, func(t string) bool {
			return t == "--step" || strings.HasPrefix(t, "--step=") || t == "-h" || t == "--help"
		})
}

// Parse reads the words of the call, `device at` and what follows.
func Parse(args []string) (Options, *Problem) {
	o := Options{Times: 1, Seconds: waitDefault}
	place := ""
	for i := 2; i < len(args); i++ {
		name, value, joined := strings.Cut(args[i], "=")
		if !strings.HasPrefix(name, "--") {
			if place != "" {
				return o, usage("one line at a time")
			}
			place = args[i]
			continue
		}
		if !slices.Contains([]string{"--tap", "--times", "--timeout"}, name) {
			return o, usage("device at has no option " + name)
		}
		if !joined {
			if i++; i >= len(args) {
				return o, usage(name + " needs a value")
			}
			value = args[i]
		}
		var err error
		switch name {
		case "--tap":
			o.Tap = value
		case "--times":
			if o.Times, err = strconv.Atoi(value); err != nil || o.Times < 1 || o.Times > linelook.TimesMost {
				return o, usage(fmt.Sprintf("--times is 1 to %d", linelook.TimesMost))
			}
		case "--timeout":
			if o.Seconds, err = strconv.ParseFloat(value, 64); err != nil || !(o.Seconds > 0 && o.Seconds <= waitMost) {
				return o, usage(fmt.Sprintf("--timeout is up to %g seconds", waitMost))
			}
		}
	}
	file, line, ok := strings.Cut(place, ":")
	n, err := strconv.Atoi(line)
	if !ok || err != nil || n < 1 || n > math.MaxInt32 || file == "" {
		return o, usage("which line? FILE:LINE, as in frostline device at App.swift:42")
	}
	o.File, o.Line = file, n
	return o, nil
}

type stepAnswer struct {
	Error   string            `json:"error"`
	Message string            `json:"message"`
	Next    string            `json:"next"`
	Who     string            `json:"who"`
	Objects []linelook.Object `json:"objects"`
	Hits    []linelook.Hit    `json:"hits"`
	OK      bool              `json:"ok"`
}

func step(ctx context.Context, invoke Invoke, args ...string) (stepAnswer, *Problem) {
	got := stepAnswer{}
	raw := invoke(ctx, args)
	if json.Unmarshal(raw, &got) != nil {
		return got, &Problem{Kind: "device-failed", Message: "The device gave no answer.", Next: nextstep.Frostline("status"), Code: 1}
	}
	if !got.OK {
		p := &Problem{Kind: got.Error, Message: got.Message, Code: 1}
		if got.Error == "usage" {
			p.Code = 2
		}
		if got.Next != "" {
			p.Next = nextstep.Words(got.Next)
		}
		return got, p
	}
	return got, nil
}

// Run looks at the line: where it is, by the build's debug information; then the app is told to look there; then what was seen.
func Run(ctx context.Context, o *Options, invoke Invoke) (Answer, *Problem) {
	out := Answer{Schema: "frostline.device at/1", Cmd: "device at", File: path.Base(o.File), Hits: []Seen{}}
	at := o.File + ":" + strconv.Itoa(o.Line)
	from, problem := step(ctx, invoke, "device", "at", at, "--step", "files")
	if problem != nil {
		return out, problem
	}
	seen, problem := find(from.Objects, o)
	if problem != nil {
		return out, problem
	}
	line, places := seen.line, seen.places
	here := path.Base(o.File) + ":" + strconv.Itoa(line)
	plan, err := json.Marshal(&linelook.Plan{Places: places, Times: o.Times})
	if err != nil {
		return out, &Problem{Kind: "device-failed", Message: err.Error(), Code: 1}
	}
	wait, times := strconv.FormatFloat(o.Seconds, 'f', -1, 64), strconv.Itoa(o.Times)
	set, problem := step(ctx, invoke, "device", "at", at, "--step", "set", "--places", string(plan), "--times", times, "--timeout", wait)
	if problem != nil {
		return out, problem
	}
	if o.Tap != "" {
		if _, problem = step(ctx, invoke, "tap", o.Tap); problem != nil {
			_, _ = step(ctx, invoke, "device", "at", at, "--step", "take", "--places", set.Who, "--timeout", "0")
			return out, problem
		}
	}
	got, problem := step(ctx, invoke, "device", "at", at, "--step", "take", "--places", set.Who, "--timeout", wait)
	if problem != nil {
		return out, problem
	}
	if len(got.Hits) == 0 {
		next := nextstep.Words("name what brings the app there with --tap: it is tapped as soon as the app looks there")
		if o.Tap != "" {
			next = nextstep.Frostline("look")
		}
		return out, &Problem{Kind: "timeout", Message: fmt.Sprintf("The app did not come by %s within %g s.", here, o.Seconds), Next: next, Code: 1}
	}
	out.OK, out.Line = true, line
	for i := range got.Hits {
		out.Hits = append(out.Hits, seen.pass(&got.Hits[i]))
	}
	return out, nil
}

// found is where the line is, and the objects that know of its file.
type found struct {
	places []linelook.Place
	files  []*object
	line   int
}

// find goes through the object files. A file of the same name in two folders is asked about: one of the two would be told as the other.
func find(all []linelook.Object, o *Options) (found, *Problem) {
	out, opened := found{}, &build{}
	defer opened.close()
	missing, have, looked := "", 0, 0
	sources := []string{}
	deadline := time.Now().Add(lookFor)
	for _, one := range all {
		if time.Now().After(deadline) {
			break
		}
		looked++
		files, err := opened.open(one, o.File)
		if errors.Is(err, fs.ErrNotExist) || errors.Is(err, fs.ErrPermission) {
			if missing == "" {
				missing = one[1]
			}
			continue
		}
		if err == nil || errors.Is(err, errOther) {
			have++
		}
		for _, file := range files {
			for _, source := range file.sources(o.File) {
				if !slices.Contains(sources, source) {
					sources = append(sources, source)
				}
				out.add(file, source, o.Line)
			}
		}
	}
	switch {
	case len(sources) > 1 && !slices.Contains(sources, o.File):
		return out, &Problem{
			Kind: "usage", Code: 2, Next: nextstep.Frostline("device", "at", shortest(sources, 0)+":"+strconv.Itoa(o.Line)),
			Message: "The app has more than one file of this name: " + strings.Join(sources[:min(len(sources), 4)], ", ") + ". Say which, by a part of its folder.",
		}
	case out.line != 0:
		out.places = out.places[:min(len(out.places), linelook.PlacesMost)]
		return out, nil
	}
	p := &Problem{Kind: "not-found", Code: 1, Next: nextstep.Help("device at")}
	switch {
	case len(sources) != 0:
		p.Message = fmt.Sprintf("%s has no code at line %d or in the %d lines after it.", path.Base(o.File), o.Line, lineAfter)
	case len(all) == 0:
		p.Message = "The program does not say what it was built from: it was stripped, or is no build of yours. Start a Debug build."
	case looked < len(all):
		p.Message = fmt.Sprintf("The app was built from %d files. %d of them were read in %g s, and none was made of %s.", len(all), looked, lookFor.Seconds(), o.File)
	case have == 0 && missing != "":
		p.Message = "The folder where the app was built is not on this machine, or is gone: " + missing + ". Build here, or ask on the machine that built it."
	case have == 0:
		p.Message = "The build has no debug information. Make a Debug build (flb build --config Debug), or compile with -g."
	case missing != "":
		p.Message = "No code of " + path.Base(o.File) + " was found, and a part of the build is not on this machine: " + missing + "."
	default:
		p.Message = "The app that runs was not built from a file " + o.File + "."
	}
	return out, p
}

// add puts in where FILE has the line, when none before it has a nearer one.
func (f *found) add(file *object, source string, want int) {
	f.files = append(f.files, file)
	most := want + lineAfter
	if f.line != 0 {
		most = f.line
	}
	line, places := file.near(source, want, most)
	if line == 0 {
		return
	}
	if line != f.line {
		f.line, f.places = line, nil
	}
	for i := range places { // code that several files have is in the program once
		one := &places[i]
		if !slices.ContainsFunc(f.places, func(p linelook.Place) bool {
			return p.Image == one.Image && p.Symbol == one.Symbol && p.Offset == one.Offset && !private(p.Symbol)
		}) {
			f.places = append(f.places, *one)
		}
	}
}

// private says that two files may each have a function of this name: one of C's or C++'s, or a closure of a name that Swift did not make unique.
func private(symbol string) bool { return !strings.HasPrefix(symbol, "_$s") }

// shortest is the end of the nth path that none of the others has.
func shortest(all []string, nth int) string {
	parts := strings.Split(all[nth], "/")
	for n := 2; n < len(parts); n++ {
		end := strings.Join(parts[len(parts)-n:], "/")
		if !slices.ContainsFunc(all, func(other string) bool { return other != all[nth] && same(other, end) }) {
			return end
		}
	}
	return all[nth]
}

// pass is one time that the app came by, with the callers' source lines as far as their files were opened.
func (f *found) pass(h *linelook.Hit) Seen {
	out := Seen{Vars: h.Vars, Thread: h.Thread, Callers: []Step{}}
	if h.Main {
		out.Thread = "main"
	} else if h.Thread == "" {
		out.Thread = "another"
	}
	if out.Vars == nil {
		out.Vars = []linelook.Value{}
	}
	for i, c := range h.Callers {
		if i == 0 {
			out.In = c.Name
			continue
		}
		if !c.Own || len(out.Callers) >= callersMost {
			continue
		}
		one := Step{In: c.Name}
		for _, file := range f.files {
			if name, line := file.lineOf(c.Symbol, c.Offset); line != 0 {
				one.File, one.Line = path.Base(name), line
				break
			}
		}
		out.Callers = append(out.Callers, one)
	}
	return out
}

// Words are the answer for a person.
func (a *Answer) Words() string {
	out := []string{}
	plain := func(text string) { out = append(out, observe.TerminalText(text)) }
	for i := range a.Hits {
		h := &a.Hits[i]
		head := fmt.Sprintf("%s:%d in %s", a.File, a.Line, h.In)
		if h.Thread != "main" {
			head += ", on the thread " + strconv.Quote(h.Thread)
		}
		if len(a.Hits) > 1 {
			head = fmt.Sprintf("%d. ", i+1) + head
		}
		plain(head)
		for _, v := range h.Vars {
			text := "(cannot be read)"
			if v.Value != nil {
				text = *v.Value
			}
			for n, line := range strings.Split(text, "\n") {
				if n == 0 {
					line = v.Name + " = " + line
				}
				plain("  " + line)
			}
			if v.Cut {
				plain("  (cut)")
			}
		}
		if len(h.Vars) == 0 {
			plain("  (no variable is kept here)")
		}
		for _, c := range h.Callers {
			line := "  called from "
			if c.Line != 0 {
				line += fmt.Sprintf("%s:%d in ", c.File, c.Line)
			}
			plain(line + c.In)
		}
	}
	return strings.Join(out, "\n")
}
