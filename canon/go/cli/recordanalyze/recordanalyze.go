// Package recordanalyze is `frostline record analyze PATH`: the app's per-frame layer export of a take (record --layers, --slowmo,
// --element, or its motion/ folder), read on the caller's machine. It answers what moved, an element's moves (curve fits), its
// sampled values, or the missed frames, with domain/motion. It needs no device and no core: it is arithmetic over the caller's files.
package recordanalyze

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/domain/motion"
	"frostline/domain/nextstep"
	"frostline/render"
)

// Help is the verb's help.
const Help = `usage: frostline record analyze PATH [--element LABEL] [--channel C,...] [--plot PNG] [--stutter] [--timeline [--fields F,...] [--every N]] [--top N] [--json]

The motion export of a take, read on this machine. PATH is a take folder (its motion/ folder), a motion folder (TAKE/motion)
or one export file (*.jsonl). It needs no device.

  (no --element)        the elements that moved, most first (--top N, default 12)
  --element LABEL       that element's moves: channel, class (linear, cubic-bezier, spring), duration, curve; a layer id is #ID
  --channel C,...       only these channels: cx,cy,w,h,opacity,eff_opacity,sx,sy,rot
  --plot PNG            write the largest move (samples and fitted curve) as a PNG
  --stutter             missed app frames (with --element: the frames that element held)
  --timeline            the element's sampled values (--fields F,... only these; --every N every Nth sample)

examples:
  frostline record /tmp/take --seconds 3 --layers ... frostline record analyze /tmp/take
  frostline record analyze /tmp/take --element "Card" --plot /tmp/curve.png
  frostline record analyze /tmp/take --element "Card" --timeline --fields cx,cy,opacity
  frostline record analyze /tmp/take --stutter
`

// options are the call's words.
type options struct {
	Path     string
	Element  string
	Plot     string
	Channels []string
	Fields   []string
	Every    int
	Top      int
	Stutter  bool
	Timeline bool
}

// refusal is a usage error, or an export that cannot be read or does not hold what was asked.
type refusal struct {
	Kind    string
	Message string
	Next    nextstep.Step
}

func (e *refusal) Error() string { return e.Message }

func usage(message string) *refusal {
	return &refusal{Kind: "usage", Message: message, Next: nextstep.Help("record analyze")}
}

// parse reads the words after `record analyze`.
func parse(words []string) (*options, *refusal) {
	o := &options{Every: 1, Top: 12}
	valued := map[string]*string{"--element": &o.Element, "--plot": &o.Plot}
	var channels, fields, every, top string
	valued["--channel"], valued["--fields"], valued["--every"], valued["--top"] = &channels, &fields, &every, &top
	seen := map[string]bool{}
	for i := 0; i < len(words); i++ {
		word := words[i]
		name, value, inline := strings.Cut(word, "=")
		switch {
		case word == "--stutter":
			o.Stutter = true
		case word == "--timeline":
			o.Timeline = true
		case valued[name] != nil:
			if seen[name] {
				return nil, usage(name + " is given twice")
			}
			seen[name] = true
			if !inline {
				if i+1 >= len(words) {
					return nil, usage(name + " needs a value")
				}
				i++
				value = words[i]
			}
			*valued[name] = value
		case strings.HasPrefix(word, "-") && word != "-":
			return nil, usage("unknown option " + word)
		case o.Path != "":
			return nil, usage("one PATH only (got " + o.Path + " and " + word + ")")
		default:
			o.Path = word
		}
	}
	if o.Path == "" {
		return nil, usage("name the take: frostline record analyze PATH")
	}
	var err *refusal
	if o.Every, err = positive("--every", every, 1); err != nil {
		return nil, err
	}
	if o.Top, err = positive("--top", top, 12); err != nil {
		return nil, err
	}
	o.Channels, o.Fields = list(channels), list(fields)
	if problem := o.check(seen); problem != nil {
		return nil, problem
	}
	return o, nil
}

func positive(name, text string, fallback int) (int, *refusal) {
	if text == "" {
		return fallback, nil
	}
	n, err := strconv.Atoi(text)
	if err != nil || n < 1 {
		return 0, usage(name + " takes a whole number of at least 1 (got " + text + ")")
	}
	return n, nil
}

func list(text string) []string {
	if text == "" {
		return nil
	}
	return strings.Split(text, ",")
}

// check refuses a flag the asked answer does not read.
func (o *options) check(seen map[string]bool) *refusal {
	if o.Stutter && o.Timeline {
		return usage("--stutter and --timeline are separate answers: give one")
	}
	only := func(flag, of string, ok bool) *refusal {
		if seen[flag] && !ok {
			return usage(flag + " is read only " + of)
		}
		return nil
	}
	analyze := o.Element != "" && !o.Stutter && !o.Timeline
	for _, e := range []*refusal{
		only("--channel", "with --element (its moves)", analyze),
		only("--plot", "with --element (its moves)", analyze),
		only("--fields", "with --timeline", o.Timeline),
		only("--every", "with --timeline", o.Timeline),
		only("--top", "without --element (the moved list)", o.Element == "" && !o.Stutter && !o.Timeline),
	} {
		if e != nil {
			return e
		}
	}
	if o.Timeline && o.Element == "" {
		return usage("--timeline needs --element LABEL")
	}
	return nil
}

// load reads the export at path: a file, a folder that holds motion.jsonl or the ring's segments, or a take whose motion/ does. The
// last string is the take's own word on its pushes, when its device landed them at once (summary.json's navigation).
func load(path string) (*motion.Export, string, string, error) {
	has := func(dir, name string) bool { _, err := os.Stat(filepath.Join(dir, name)); return err == nil }
	info, err := os.Stat(path)
	if err != nil {
		return nil, path, "", &motion.ErrNoExport{Where: path}
	}
	dir, names := path, []string{"motion.jsonl", "frostline-motion.1.jsonl", "frostline-motion.jsonl"}
	if !info.IsDir() {
		dir, names = filepath.Dir(path), []string{filepath.Base(path)}
	} else if !has(path, names[0]) && !has(path, names[1]) && !has(path, names[2]) && has(path, "motion") {
		dir = filepath.Join(path, "motion") // a take's export
	}
	if info.IsDir() && has(dir, "motion.jsonl") {
		names = names[:1] // the stop's merged export; else the ring, older segment first
	} else if info.IsDir() {
		names = names[1:]
	}
	src := &motion.Source{Dir: dir}
	var opened []*os.File
	defer func() {
		for _, file := range opened {
			_ = file.Close()
		}
	}()
	for _, name := range names {
		file, openErr := os.Open(filepath.Join(dir, name)) //nolint:gosec // the caller's own take, read as the caller
		if openErr != nil {
			continue
		}
		opened = append(opened, file)
		src.Files = append(src.Files, file)
	}
	src.TreeStart, _ = os.ReadFile(filepath.Join(dir, "tree-start.json")) //nolint:gosec // beside the export
	src.TreeStop, _ = os.ReadFile(filepath.Join(dir, "tree-stop.json"))   //nolint:gosec // beside the export
	var take struct{ Navigation string }
	if raw, readErr := os.ReadFile(filepath.Join(path, "summary.json")); readErr == nil { //nolint:gosec // the caller's own take
		_ = json.Unmarshal(raw, &take)
	}
	mo, err := motion.Load(src, dir)
	return mo, dir, take.Navigation, err
}

// reply is the answer, its keys in order.
type reply struct {
	vals map[string]any
	keys []string
}

func newReply() *reply { return &reply{vals: map[string]any{}} }

// set adds or replaces a key.
func (r *reply) set(key string, v any) *reply {
	if _, ok := r.vals[key]; !ok {
		r.keys = append(r.keys, key)
	}
	r.vals[key] = v
	return r
}

// MarshalJSON writes the keys in order, with no HTML escaping (labels are the app's text).
func (r *reply) MarshalJSON() ([]byte, error) {
	var buf bytes.Buffer
	buf.WriteByte('{')
	for i, key := range r.keys {
		if i > 0 {
			buf.WriteString(", ")
		}
		if err := encode(&buf, key); err != nil {
			return nil, err
		}
		buf.WriteString(": ")
		if err := encode(&buf, r.vals[key]); err != nil {
			return nil, err
		}
	}
	buf.WriteByte('}')
	return buf.Bytes(), nil
}

func encode(w *bytes.Buffer, v any) error {
	var one bytes.Buffer
	enc := json.NewEncoder(&one)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return err
	}
	w.Write(bytes.TrimRight(one.Bytes(), "\n"))
	return nil
}

// write writes the reply as one JSON line.
func (r *reply) write(w io.Writer) error {
	var buf bytes.Buffer
	if err := encode(&buf, r); err != nil {
		return err
	}
	buf.WriteByte('\n')
	_, err := w.Write(buf.Bytes())
	return err
}

// run answers the call.
func run(o *options) (*reply, *refusal) {
	mo, dir, navigation, err := load(o.Path)
	if err != nil {
		return nil, refused(err, dir)
	}
	r, problem := answer(mo, dir, o)
	if r != nil && navigation != "" {
		r.set("navigation", navigation)
	}
	return r, problem
}

func answer(mo *motion.Export, dir string, o *options) (*reply, *refusal) {
	if o.Stutter {
		return stutter(mo, dir, o.Element)
	}
	if o.Element == "" {
		return listing(mo, dir, o.Top), nil
	}
	id, err := mo.Resolve(o.Element)
	if err != nil {
		return nil, refused(err, dir)
	}
	if o.Timeline {
		return timeline(mo, dir, id, o), nil
	}
	return analyze(mo, dir, id, o)
}

// refused is what an export at dir did not answer.
func refused(err error, dir string) *refusal {
	var none *motion.ErrNoExport
	var bad *motion.Error
	switch {
	case errors.As(err, &none):
		return &refusal{Kind: "usage", Message: err.Error(), Next: nextstep.Help("record").Hint("record into a new folder with --layers; that take can be analyzed")}
	case errors.As(err, &bad):
		return &refusal{Kind: "usage", Message: err.Error(), Next: nextstep.Frostline("record", "analyze", dir).Hint("it lists the elements that moved, with their labels")}
	}
	return &refusal{Kind: "internal", Message: err.Error()}
}

func listing(mo *motion.Export, dir string, top int) *reply {
	moved := mo.Moved(top)
	r := newReply().set("ok", true).set("dir", dir).set("frames", len(mo.Frames)).set("span_s", mo.SpanS(0)).set("moved", moved)
	if len(moved) == 0 {
		return r.set("note", "nothing moved in the export")
	}
	first := moved[0]
	name := first.String("label")
	if name == "" {
		name = "#" + strconv.FormatInt(first.Int("id"), 10)
	}
	return r.say(nextstep.Frostline("record", "analyze", dir, "--element", name))
}

// say adds a next step: an analysis of a take is about no device.
func (r *reply) say(next nextstep.Step) *reply {
	said := next.Said("")
	r.set("next", said.Next)
	if said.Hint != "" {
		r.set("hint", said.Hint)
	}
	return r
}

func stutter(mo *motion.Export, dir, element string) (*reply, *refusal) {
	var id int64
	if element != "" {
		var err error
		if id, err = mo.Resolve(element); err != nil {
			return nil, refused(err, dir)
		}
	}
	out, err := mo.Stutter(id, element != "", 0)
	if err != nil {
		return nil, refused(err, dir)
	}
	r := newReply()
	for _, key := range out.Keys() {
		r.set(key, out.Raw(key))
	}
	return r.set("ok", true).set("dir", dir).set("hitch_count", out.Count("hitches")), nil
}

func timeline(mo *motion.Export, dir string, id int64, o *options) *reply {
	rows := mo.Timeline(id, o.Every)
	if len(o.Fields) > 0 {
		keep := map[string]bool{"t": true}
		for _, k := range o.Fields {
			keep[k] = true
		}
		for i, row := range rows {
			kept := motion.NewObject()
			for _, key := range row.Keys() {
				if keep[key] {
					kept.SetRaw(key, row.Raw(key))
				}
			}
			rows[i] = kept
		}
	}
	return newReply().set("ok", true).set("dir", dir).set("element", mo.Describe(id)).set("time_base", "s from motion start (app clock)").
		set("samples", len(rows)).set("timeline", rows)
}

func analyze(mo *motion.Export, dir string, id int64, o *options) (*reply, *refusal) {
	moves, err := mo.Analyze(id, o.Channels)
	if err != nil {
		return nil, refused(err, dir)
	}
	r := newReply().set("ok", true).set("dir", dir).set("element", mo.Describe(id)).set("moves", moves)
	if len(moves) == 0 {
		return r.set("note", "this element did not move in the export").
			say(nextstep.Frostline("record", "analyze", dir).Hint("it lists the elements that moved")), nil
	}
	if o.Plot != "" {
		png, err := mo.Plot(id, motion.PlotPick(moves))
		if err != nil {
			return nil, refused(err, dir)
		}
		if err := os.WriteFile(o.Plot, png, 0o644); err != nil { //nolint:gosec // the caller's own file, under the caller's umask
			return nil, &refusal{Kind: "permission", Message: "cannot write the plot: " + err.Error()}
		}
		r.set("plot", o.Plot)
	}
	return r, nil
}

// Route runs `frostline record analyze PATH` (and its help) when tokens are that command: refuse writes a refusal in the front's
// envelope, fail an internal error. It answers on out: one JSON line with asJSON, else the same indented.
func Route(tokens []string, out io.Writer, asJSON bool, refuse func(kind render.ClientErrorKind, message string, next nextstep.Step, code int) int,
	fail func(error) int) (int, bool) {
	if len(tokens) == 3 && tokens[0] == "help" && tokens[1] == "record" && tokens[2] == "analyze" {
		_, _ = io.WriteString(out, Help)
		return 0, true
	}
	if len(tokens) < 2 || tokens[0] != "record" || tokens[1] != "analyze" {
		return 0, false
	}
	for _, word := range tokens[2:] {
		if word == "-h" || word == "--help" {
			_, _ = io.WriteString(out, Help)
			return 0, true
		}
	}
	o, problem := parse(tokens[2:])
	var r *reply
	if problem == nil {
		r, problem = run(o)
	}
	switch {
	case problem != nil && problem.Kind == "usage":
		return refuse(render.ClientUsage, problem.Message, problem.Next, 2), true
	case problem != nil && problem.Kind == "permission":
		return refuse(render.ClientPermission, problem.Message, nextstep.Words("name a PNG path you can write"), 1), true
	case problem != nil:
		return fail(problem), true
	}
	var line bytes.Buffer
	if err := r.write(&line); err != nil {
		return fail(err), true
	}
	if !asJSON {
		var pretty bytes.Buffer
		if json.Indent(&pretty, line.Bytes(), "", "  ") == nil {
			line = pretty
		}
	}
	if _, err := out.Write(line.Bytes()); err != nil {
		return fail(err), true
	}
	return 0, true
}
