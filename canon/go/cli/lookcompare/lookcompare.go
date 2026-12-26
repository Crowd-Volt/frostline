// Package lookcompare is `frostline look --compare BASELINE.png`. It runs on the caller's side: it takes the screen as a PNG with an
// ordinary `look --out -` (and the tree with one `look --raw` when an element is masked by its label) and compares every pixel with
// the baseline here. The baseline never leaves the caller's machine, and the core opens no caller path.
package lookcompare

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/cli/lookcall"
	"frostline/cli/lookdiff"
	"frostline/domain/nextstep"
	"frostline/schema"
)

const noScreen = lookcall.NoScreen

// aBaseline is the next step of a call whose baseline is none: no command, as saving one there could replace a file of the caller's.
func aBaseline() nextstep.Step {
	return nextstep.Help("look").Hint("a baseline is the PNG that a look with --out PATH saves; --scale native keeps every pixel")
}

// Front is what a compare needs from the command that runs it.
type Front = lookcall.Front

type failure = lookcall.Failure

func usage(next nextstep.Step, format string, a ...any) *failure {
	return lookcall.Usage(next, fmt.Sprintf(format, a...))
}

type request struct {
	baseline, diffOut string
	masks             []string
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
	if problem != nil {
		return problem.End(front)
	}
	return write(front, &result)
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
	wide, high := baseline.W/scale, baseline.H/scale // the screen in points
	masks, problem := namedMasks(asked.masks, wide, high)
	if problem != nil {
		return result, problem
	}
	if len(asked.labels) > 0 {
		raw := true
		tree, failed := look(ctx, front, args, &schema.LookArgs{Raw: &raw})
		if failed != nil {
			return result, failed
		}
		found, failed := labelMasks(tree, asked.labels, wide, high)
		if failed != nil {
			return result, failed
		}
		masks = append(masks, found...)
	}
	toStdout, native := "-", "native"
	set := &schema.LookArgs{Out: &toStdout}
	if scale > 1 {
		set.Scale = &native
	}
	data, problem := look(ctx, front, args, set)
	if problem != nil {
		return result, problem
	}
	screen, err := lookdiff.DecodePNG(data)
	if err != nil {
		return result, &failure{Kind: noScreen, Message: fmt.Sprintf("the screen's PNG cannot be compared (%d bytes): %v", len(data), err),
			Next: nextstep.Frostline("look"), Code: 125}
	}
	if screen.W != baseline.W || screen.H != baseline.H {
		return result, usage(nextstep.Words("turn the device back, or save a new baseline: a look with --out PATH"),
			"baseline is %dx%d; the screen is %dx%d", baseline.W, baseline.H, screen.W, screen.H)
	}
	found := diffPixels(&baseline, screen, masks, scale, asked.tolerance)
	if found.compared == 0 {
		return result, usage(nextstep.Help("look"), "the masks cover the whole screen: nothing is left to compare")
	}
	name := "points"
	if scale > 1 {
		name = "native"
	}
	result = report{Baseline: asked.baseline, Size: [2]int{screen.W, screen.H}, Scale: name, Tolerance: asked.tolerance,
		Threshold: asked.threshold, Changed: found.differing, Compared: found.compared,
		Pct: lookdiff.Round(percent(found.differing, found.compared), 6), Regions: found.regions(scale), Masks: masks}
	if asked.diffOut != "" {
		// #nosec G306 -- a picture the caller asked for, readable like one `look --out` writes
		if err := os.WriteFile(asked.diffOut, found.picture(screen), 0o644); err != nil {
			return result, &failure{Kind: noScreen, Message: "could not write the diff: " + err.Error(), Next: nextstep.Words("check the --diff-out path"), Code: 125}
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
		return asked, usage(nextstep.Help("look"), "invalid look arguments: %v", err)
	}
	if typed.Compare == nil {
		return asked, usage(nextstep.Help("look").Hint("give --compare the PNG of the baseline"),
			"--tolerance, --threshold, --mask, --mask-label and --diff-out are options of --compare")
	}
	if given := lookcall.OtherReads(&typed); given != "" {
		given = strings.Replace(given, "--scale", "--scale (the baseline's size picks it)", 1)
		return asked, usage(nextstep.Help("look"), "look --compare compares the pixels and reads nothing else: leave out %s", given)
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
		return usage(aBaseline(), "--compare needs the path of a baseline PNG")
	}
	return nil
}

func readDiffOut(asked *request, typed *schema.LookArgs, home string) *failure {
	if typed.DiffOut == nil {
		return nil
	}
	if asked.diffOut = expand(*typed.DiffOut, home); asked.diffOut == "" || asked.diffOut == "-" {
		return usage(nextstep.Help("look"), "--diff-out needs a file path")
	}
	return nil
}

func readTolerance(asked *request, typed *schema.LookArgs, _ string) *failure {
	if typed.Tolerance == nil {
		return nil
	}
	if *typed.Tolerance < 0 || *typed.Tolerance > 255 {
		return usage(nextstep.Help("look"), "--tolerance is 0 to 255")
	}
	asked.tolerance = int(*typed.Tolerance)
	return nil
}

func readThreshold(asked *request, typed *schema.LookArgs, _ string) *failure {
	if typed.Threshold == nil {
		return nil
	}
	if !(*typed.Threshold >= 0 && *typed.Threshold <= 100) {
		return usage(nextstep.Help("look"), "--threshold is a percentage, 0 to 100")
	}
	asked.threshold = *typed.Threshold
	return nil
}

func readMasks(asked *request, typed *schema.LookArgs, _ string) *failure {
	asked.masks = typed.Mask
	return nil
}

func readMaskLabels(asked *request, typed *schema.LookArgs, _ string) *failure {
	for _, label := range typed.MaskLabel {
		if strings.TrimSpace(label) == "" {
			return usage(nextstep.Help("look"), "--mask-label needs a label")
		}
	}
	asked.labels = typed.MaskLabel
	return nil
}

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
		return none, 0, usage(noBaseline(path, err), "cannot read the baseline: %v", err)
	}
	if len(data) > lookdiff.MaxPNGBytes {
		return none, 0, usage(aBaseline(), "the baseline cannot be read: it is above %d MiB", lookdiff.MaxPNGBytes>>20)
	}
	w, h, ok := lookdiff.PNGSize(data)
	if !ok {
		return none, 0, usage(aBaseline(), "the baseline cannot be read: %s is not a PNG", path)
	}
	_, scale, ok := schema.ScreenOf(w, h)
	if !ok {
		return none, 0, usage(aBaseline(), "baseline is %dx%d: no device has a screen of that size, in points or native", w, h)
	}
	image, err := lookdiff.DecodePNG(data)
	if err != nil {
		return none, 0, usage(aBaseline(), "the baseline cannot be read: it must be an 8-bit RGB or RGBA PNG that is not interlaced")
	}
	return *image, scale, nil
}

// noBaseline is the next step for a baseline that cannot be read: one that is not there is made by a look.
func noBaseline(path string, err error) nextstep.Step {
	if errors.Is(err, fs.ErrNotExist) {
		return nextstep.Frostline("look", "--out", path).Hint("it saves this screen as the baseline; --scale native keeps every pixel")
	}
	return aBaseline()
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
	return io.ReadAll(io.LimitReader(file, int64(lookdiff.MaxPNGBytes)+1))
}

// diffDestination refuses, before anything is captured, a --diff-out that cannot be written or would replace the baseline.
func diffDestination(path, baseline string) *failure {
	refuse := func(why string) *failure {
		return usage(nextstep.Words("choose another --diff-out path"), "--diff-out %s %s", path, why)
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
func look(ctx context.Context, front *Front, args schema.RawArgs, set *schema.LookArgs) ([]byte, *failure) {
	return lookcall.Look(ctx, front, args, Handles(), set)
}

func percent(part, whole int) float64 { return float64(part*100) / float64(whole) }

// write prints the result: one line for a person, one object for a program.
func write(front *Front, result *report) int {
	passed := percent(result.Changed, result.Compared) <= result.Threshold
	code := 0
	message, next := "", nextstep.Said{}
	if !passed {
		code = 1
		message = fmt.Sprintf("%s%% of pixels differ (threshold %s%%)", shownPercent(result), number(result.Threshold))
		next = failedNext(result).Said(front.Device)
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
	_, _ = fmt.Fprintf(front.Stderr, "✗ %s\n%s\n", message, strings.Join(next.Lines(), "\n"))
	return code
}

func writeJSON(front *Front, result *report, message string, next nextstep.Said, code int) int {
	reply := struct {
		Compare *report `json:"compare"`
		Command string  `json:"cmd"`
		Error   string  `json:"error,omitempty"`
		Message string  `json:"message,omitempty"`
		nextstep.Said
		Exit int  `json:"exit,omitempty"`
		OK   bool `json:"ok"`
	}{Compare: result, Command: "look", Message: message, Said: next, Exit: code, OK: code == 0}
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

// failedNext shows what changed. Saving the new screen over the baseline is the other way on, never the first: the test would pass from then on.
func failedNext(result *report) nextstep.Step {
	save := []string{"look", "--out", result.Baseline}
	if result.Scale == "native" {
		save = append(save, "--scale", "native")
	}
	see, what := nextstep.Frostline("look", "--compare", result.Baseline, "--diff-out", "diff.png"), "it writes a picture of what changed"
	if result.Diff != nil {
		see, what = nextstep.Frostline("look"), "see what changed in "+*result.Diff
	}
	return see.Or(nextstep.Frostline(save...)).Hint(what + "; if the new screen is right, the other command saves it as the baseline")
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
