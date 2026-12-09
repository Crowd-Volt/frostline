// Package lookcompare is `frostline look --compare BASELINE.png`. It runs on the caller's side: it takes the screen as a PNG with an
// ordinary `look --out -` (and the tree with one `look --raw` when an element is masked by its label) and compares every pixel with
// the baseline here. The baseline never leaves the caller's machine, and the core opens no caller path.
package lookcompare

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/cli/lookdiff"
	"frostline/schema"
)

// The screen of a Frostline device: its size in points, and how many pixels a point is at --scale native.
const (
	pointsWide  = 402
	pointsHigh  = 874
	nativeScale = 3
)

const (
	usageKind   = "usage"
	noScreen    = "publication"
	saveNext    = "save the baseline with frostline look --out BASELINE.png (add --scale native for 3x)"
	compareNext = "frostline help look"
)

// Front is what a compare needs from the command that runs it.
type Front struct {
	// Look runs one look with args, writing to stdout and stderr, and returns its exit code.
	Look func(ctx context.Context, args schema.RawArgs, stdout, stderr io.Writer) int
	// Refuse writes an error the way every command does and returns code.
	Refuse func(kind, message, next string, code int) int
	Stdout io.Writer
	Stderr io.Writer
	Home   string
	JSON   bool
}

// failure ends a compare that has no result to report.
type failure struct {
	kind, message, next string
	code                int
}

func usage(next, format string, a ...any) *failure {
	return &failure{kind: usageKind, message: fmt.Sprintf(format, a...), next: next, code: 2}
}

type request struct {
	baseline, diffOut string
	rects             []Mask
	labels            []string
	threshold         float64
	tolerance         int
}

type report struct {
	Diff      *string           `json:"diff"`
	Baseline  string            `json:"baseline"`
	Scale     string            `json:"scale"`
	Regions   []lookdiff.Region `json:"regions"`
	Masks     []Mask            `json:"masks"`
	Size      [2]int            `json:"size"`
	Tolerance int               `json:"tolerance"`
	Threshold float64           `json:"threshold_pct"`
	Changed   int               `json:"changed_pixels"`
	Compared  int               `json:"compared_pixels"`
	Pct       float64           `json:"changed_pct"`
}

// Run compares the screen with the baseline, writes the reply and returns the exit code: 0 when they match, 1 (an expectation that
// failed) when more pixels differ than the threshold allows.
func Run(ctx context.Context, args schema.RawArgs, front *Front) int {
	result, problem := compare(ctx, args, front)
	switch {
	case problem == nil:
		return write(front, &result)
	case problem.kind == "":
		return problem.code // interrupted: nothing to say
	default:
		return front.Refuse(problem.kind, problem.message, problem.next, problem.code)
	}
}

func compare(ctx context.Context, args schema.RawArgs, front *Front) (result report, _ *failure) {
	asked, problem := parse(args, front.Home)
	if problem != nil {
		return result, problem
	}
	baseline, scale, problem := readBaseline(asked.baseline)
	if problem != nil {
		return result, problem
	}
	if asked.diffOut != "" {
		if refused := diffDestination(asked.diffOut, asked.baseline); refused != nil {
			return result, refused
		}
	}
	masks := append([]Mask{}, asked.rects...)
	if len(asked.labels) > 0 {
		tree, failed := look(ctx, front, args, map[string]any{"raw": true})
		if failed != nil {
			return result, failed
		}
		found, failed := labelMasks(tree, asked.labels)
		if failed != nil {
			return result, failed
		}
		masks = append(masks, found...)
	}
	set := map[string]any{"out": "-"}
	if scale == nativeScale {
		set["scale"] = "native"
	}
	data, problem := look(ctx, front, args, set)
	if problem != nil {
		return result, problem
	}
	screen, err := lookdiff.DecodePNG(data)
	if err != nil {
		return result, &failure{kind: noScreen, message: fmt.Sprintf("the screen's PNG cannot be compared (%d bytes): %v", len(data), err),
			next: "frostline look --out PATH", code: 125}
	}
	if screen.W != baseline.W || screen.H != baseline.H {
		return result, usage("rotate the device back, or save a new baseline with frostline look --out",
			"baseline is %dx%d; the screen is %dx%d", baseline.W, baseline.H, screen.W, screen.H)
	}
	found := diffPixels(&baseline, screen, masks, scale, asked.tolerance)
	if found.compared == 0 {
		return result, usage(compareNext, "the masks cover the whole screen: nothing is left to compare")
	}
	name := "points"
	if scale == nativeScale {
		name = "native"
	}
	result = report{Baseline: asked.baseline, Size: [2]int{screen.W, screen.H}, Scale: name, Tolerance: asked.tolerance,
		Threshold: asked.threshold, Changed: found.differing, Compared: found.compared,
		Pct: lookdiff.Round(percent(found.differing, found.compared), 6), Regions: found.regions(scale), Masks: masks}
	if asked.diffOut != "" {
		// #nosec G306 -- a picture the caller asked for, readable like one `look --out` writes
		if err := os.WriteFile(asked.diffOut, found.picture(screen), 0o644); err != nil {
			return result, &failure{kind: noScreen, message: "could not write the diff: " + err.Error(), next: "check the --diff-out path", code: 125}
		}
		result.Diff = &asked.diffOut
	}
	return result, nil
}

// parse reads the compare's own arguments and refuses what a compare cannot honour.
func parse(args schema.RawArgs, home string) (asked request, _ *failure) {
	var typed schema.LookArgs
	data, err := json.Marshal(args)
	if err == nil {
		err = json.Unmarshal(data, &typed)
	}
	if err != nil {
		return asked, usage(compareNext, "invalid look arguments: %v", err)
	}
	if typed.Compare == nil {
		return asked, usage("frostline look --compare BASELINE.png",
			"--tolerance, --threshold, --mask, --mask-label and --diff-out are options of --compare")
	}
	if given := otherReads(&typed); given != "" {
		return asked, usage(compareNext, "look --compare compares the pixels and reads nothing else: leave out %s", given)
	}
	for _, own := range options() {
		if problem := own.read(&asked, &typed, home); problem != nil {
			return asked, problem
		}
	}
	return asked, nil
}

// option is one argument of look that belongs to a compare, with the code that reads it.
type option struct {
	read func(asked *request, typed *schema.LookArgs, home string) *failure
	name string
}

// options are the arguments a compare consumes, in the order it refuses them. Which arguments are the front's is the catalog's
// `front` mark (verbs.json); the test of cli/frontargs holds this table to it.
func options() []option {
	return []option{
		{name: "compare", read: readPath},
		{name: "diff_out", read: readDiffOut},
		{name: "tolerance", read: readTolerance},
		{name: "threshold", read: readThreshold},
		{name: "mask", read: readMasks},
		{name: "mask_label", read: readMaskLabels},
	}
}

// Handles lists the arguments of look a compare consumes.
func Handles() []string {
	var names []string
	for _, own := range options() {
		names = append(names, own.name)
	}
	return names
}

func readPath(asked *request, typed *schema.LookArgs, home string) *failure {
	if typed.Compare != nil {
		asked.baseline = expand(*typed.Compare, home)
	}
	if asked.baseline == "" || asked.baseline == "-" {
		return usage(saveNext, "--compare needs the path of a baseline PNG")
	}
	return nil
}

func readDiffOut(asked *request, typed *schema.LookArgs, home string) *failure {
	if typed.DiffOut == nil {
		return nil
	}
	if asked.diffOut = expand(*typed.DiffOut, home); asked.diffOut == "" || asked.diffOut == "-" {
		return usage(compareNext, "--diff-out needs a file path")
	}
	return nil
}

func readTolerance(asked *request, typed *schema.LookArgs, _ string) *failure {
	if typed.Tolerance == nil {
		return nil
	}
	if *typed.Tolerance < 0 || *typed.Tolerance > 255 {
		return usage(compareNext, "--tolerance is 0 to 255")
	}
	asked.tolerance = int(*typed.Tolerance)
	return nil
}

func readThreshold(asked *request, typed *schema.LookArgs, _ string) *failure {
	if typed.Threshold == nil {
		return nil
	}
	if !(*typed.Threshold >= 0 && *typed.Threshold <= 100) {
		return usage(compareNext, "--threshold is a percentage, 0 to 100")
	}
	asked.threshold = *typed.Threshold
	return nil
}

func readMasks(asked *request, typed *schema.LookArgs, _ string) *failure {
	for _, spec := range typed.Mask {
		mask, problem := parseMask(spec)
		if problem != nil {
			return problem
		}
		asked.rects = append(asked.rects, mask)
	}
	return nil
}

func readMaskLabels(asked *request, typed *schema.LookArgs, _ string) *failure {
	for _, label := range typed.MaskLabel {
		if strings.TrimSpace(label) == "" {
			return usage(compareNext, "--mask-label needs a label")
		}
	}
	asked.labels = typed.MaskLabel
	return nil
}

// otherReads names the arguments of a look that ask for something a compare does not give.
func otherReads(a *schema.LookArgs) string {
	on := func(v *bool) bool { return v != nil && *v }
	var given []string
	for _, c := range []struct {
		flag string
		set  bool
	}{
		{"--out", a.Out != nil}, {"--scale (the baseline's size picks it)", a.Scale != nil}, {"--image", on(a.Image)}, {"--zoom", a.Zoom != nil},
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

func expand(path, home string) string {
	if home != "" && (path == "~" || strings.HasPrefix(path, "~/")) {
		return filepath.Join(home, strings.TrimPrefix(path, "~"))
	}
	return path
}

// readBaseline reads the baseline and picks the scale its size is a screen of.
func readBaseline(path string) (none lookdiff.Image, _ int, _ *failure) {
	data, err := readBounded(path)
	if err != nil {
		return none, 0, usage(saveNext, "cannot read the baseline: %v", err)
	}
	if len(data) > lookdiff.MaxPNGBytes {
		return none, 0, usage(saveNext, "the baseline cannot be read: it is above %d MiB", lookdiff.MaxPNGBytes>>20)
	}
	w, h, ok := lookdiff.PNGSize(data)
	if !ok {
		return none, 0, usage(saveNext, "the baseline cannot be read: %s is not a PNG", path)
	}
	scale := 0
	switch {
	case w == pointsWide && h == pointsHigh:
		scale = 1
	case w == pointsWide*nativeScale && h == pointsHigh*nativeScale:
		scale = nativeScale
	default:
		return none, 0, usage(saveNext, "baseline is %dx%d; this device's screen is %dx%d points / %dx%d native",
			w, h, pointsWide, pointsHigh, pointsWide*nativeScale, pointsHigh*nativeScale)
	}
	image, err := lookdiff.DecodePNG(data)
	if err != nil {
		return none, 0, usage(saveNext, "the baseline cannot be read: it must be an 8-bit RGB or RGBA PNG that is not interlaced")
	}
	return *image, scale, nil
}

// readBounded reads at most one byte more than a picture may have. The path is the caller's own file on the caller's machine.
func readBounded(path string) (data []byte, err error) {
	info, err := os.Stat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("%s is not a file", path)
	}
	file, err := os.Open(path) // #nosec G304 -- the caller names their own baseline
	if err != nil {
		return nil, err
	}
	defer func() { err = errors.Join(err, file.Close()) }()
	return io.ReadAll(io.LimitReader(file, lookdiff.MaxPNGBytes+1))
}

// diffDestination refuses, before anything is captured, a --diff-out that cannot be written or would replace the baseline.
func diffDestination(path, baseline string) *failure {
	refuse := func(why string) *failure {
		return usage("choose another --diff-out path", "--diff-out %s %s", path, why)
	}
	info, err := os.Stat(path)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		if parent, parentErr := os.Stat(filepath.Dir(path)); parentErr != nil || !parent.IsDir() {
			return refuse("is not in an existing directory")
		}
		return nil
	case err != nil:
		return refuse("cannot be used: " + err.Error())
	case !info.Mode().IsRegular():
		return refuse("is not a file")
	}
	if base, err := os.Stat(baseline); err == nil && os.SameFile(base, info) {
		return refuse("is the baseline itself")
	}
	return nil
}

// look runs one look of the same call with the compare's options taken out and set put in, and returns what it wrote to stdout.
func look(ctx context.Context, front *Front, args schema.RawArgs, set map[string]any) ([]byte, *failure) {
	plain := maps.Clone(args)
	for _, own := range options() {
		delete(plain, own.name)
	}
	for name, value := range set {
		raw, err := json.Marshal(value)
		if err != nil {
			return nil, usage(compareNext, "invalid look arguments: %v", err)
		}
		plain[name] = raw
	}
	var stdout, stderr bytes.Buffer
	code := front.Look(ctx, plain, &stdout, &stderr)
	switch {
	case code == 130:
		return nil, &failure{code: code}
	case code == 0 && stdout.Len() > 0:
		return stdout.Bytes(), nil
	}
	return nil, lookFailure(code, stdout.Bytes(), stderr.Bytes())
}

// lookFailure keeps the look's own error, class and exit code.
func lookFailure(code int, stdout, stderr []byte) *failure {
	var answer struct {
		Error   string `json:"error"`
		Message string `json:"message"`
		Next    string `json:"next"`
	}
	last := bytes.TrimSpace(stdout)
	if index := bytes.LastIndexByte(last, '\n'); index != -1 {
		last = last[index+1:]
	}
	if code != 0 && json.Unmarshal(last, &answer) == nil && answer.Error != "" {
		if answer.Next == "" {
			answer.Next = "frostline status"
		}
		return &failure{kind: answer.Error, message: answer.Message, next: answer.Next, code: code}
	}
	message := strings.TrimPrefix(strings.TrimSpace(string(stderr)), "frostline: ")
	if code == 0 {
		code, message = 125, "the service returned no screen"
	} else if message == "" {
		message = "the look failed with exit " + strconv.Itoa(code)
	}
	return &failure{kind: noScreen, message: message, next: "frostline status", code: code}
}

func percent(part, whole int) float64 { return float64(part*100) / float64(whole) }

// write prints the result: one line for a person, one object for a program.
func write(front *Front, result *report) int {
	passed := percent(result.Changed, result.Compared) <= result.Threshold
	code := 0
	message, next := "", ""
	if !passed {
		code = 1
		message = fmt.Sprintf("%s%% of pixels differ (threshold %s%%)", shownPercent(result), number(result.Threshold))
		next = failedNext(result)
	}
	if front.JSON {
		return writeJSON(front, result, message, next, code)
	}
	if passed {
		_, _ = fmt.Fprintf(front.Stdout, "✓ matches %s (%.2f%% of %s pixels differ)\n", result.Baseline,
			percent(result.Changed, result.Compared), grouped(result.Compared))
		return code
	}
	if result.Diff != nil {
		message += "; diff: " + *result.Diff
	}
	_, _ = fmt.Fprintf(front.Stderr, "✗ %s\n  Next:  %s\n", message, next)
	return code
}

func writeJSON(front *Front, result *report, message, next string, code int) int {
	reply := struct {
		Compare *report `json:"compare"`
		Command string  `json:"cmd"`
		Error   string  `json:"error,omitempty"`
		Message string  `json:"message,omitempty"`
		Next    string  `json:"next,omitempty"`
		Exit    int     `json:"exit,omitempty"`
		OK      bool    `json:"ok"`
	}{Compare: result, Command: "look", Message: message, Next: next, Exit: code, OK: code == 0}
	if code != 0 {
		reply.Error = "expectation" // the class of a failed `expect`
	}
	encoder := json.NewEncoder(front.Stdout)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(reply); err != nil {
		_, _ = fmt.Fprintln(front.Stderr, "frostline:", err)
		return 125
	}
	return code
}

func failedNext(result *report) string {
	save := "frostline look --out " + quoted(result.Baseline)
	if result.Scale == "native" {
		save += " --scale native"
	}
	see := "frostline look --compare " + quoted(result.Baseline) + " --diff-out diff.png shows what changed"
	if result.Diff != nil {
		see = "open " + *result.Diff
	}
	return see + "; if the new screen is right, save it with " + save
}

// quoted is a path as a shell word, quoted only when it needs it.
func quoted(path string) string {
	plain := func(r rune) bool {
		return r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || strings.ContainsRune("_-./+=,:@%", r)
	}
	if strings.IndexFunc(path, func(r rune) bool { return !plain(r) }) == -1 {
		return path
	}
	return "'" + strings.ReplaceAll(path, "'", `'\''`) + "'"
}

func number(v float64) string { return strconv.FormatFloat(v, 'f', -1, 64) }

// shownPercent is a failing share with two decimals, or as many more as it takes to read as above the threshold.
func shownPercent(result *report) string {
	exact := percent(result.Changed, result.Compared)
	for digits := 2; digits <= 8; digits++ {
		if lookdiff.Round(exact, digits) > result.Threshold {
			return strconv.FormatFloat(exact, 'f', digits, 64)
		}
	}
	return number(exact)
}

// grouped is n with a comma between its thousands.
func grouped(n int) string {
	digits := strconv.Itoa(n)
	for i := len(digits) - 3; i > 0; i -= 3 {
		digits = digits[:i] + "," + digits[i:]
	}
	return digits
}
