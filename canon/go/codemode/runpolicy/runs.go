package runpolicy

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/codemode/runjson"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
)

// jsonValue is a decoded JSON value (runjson): nil, bool, json.Number, string, []any or runjson.Object.
type jsonValue = any

// RunListScan is how many runs a scoped run list asks the CLI for; the device's own are kept after.
const RunListScan = 200

// runRefusalStep pads a refused run name: it is answered at the next whole step after the call began. `run show` of another
// device's real run takes longer than of a missing name (lab, n=20: p99 0.50 s against 0.34 s), so both are padded to the
// same deadline.
const runRefusalStep = time.Second

// Runs is how the policy reads the account's runs for a scoped call.
type Runs interface {
	// CLI runs one frostline command as a registered child of the token (frostline_run_policy.run_cli): its exit status and
	// standard output. An error (a *Refused such as busy) ends the call.
	CLI(ctx context.Context, cmd []string) (code int, out []byte, err error)
	// RunSession is the run's own copy of its session record, which the core keeps in its store (frostline_sessions.run_session):
	// false when there is none or it cannot be read.
	RunSession(ctx context.Context, runID string) (runjson.Object, bool)
}

// runDevice is the device a run record was made on (the 'device' of the run's own copy of its session record; the default
// device has none, nil), and false when the record cannot be read (then it is nobody's: fail closed).
func runDevice(ctx context.Context, runs Runs, path any) (any, bool) {
	p, ok := path.(string)
	if !ok || !strings.HasPrefix(p, "/") {
		return nil, false
	}
	doc, found := runs.RunSession(ctx, pathName(p))
	if !found {
		return nil, false
	}
	return doc["device"], true
}

// pathName is Path(p).name: the last part of a path, trailing slashes and "." parts dropped.
func pathName(p string) string {
	parts := strings.Split(p, "/")
	for i := len(parts) - 1; i >= 0; i-- {
		if parts[i] != "" && parts[i] != "." {
			return parts[i]
		}
	}
	return ""
}

// sameDevice is _same_device: (a or None) == (b or None), a a run record's device (any JSON value).
func sameDevice(a any, b *string) bool {
	if !runjson.Truthy(a) {
		return b == nil || *b == ""
	}
	s, ok := a.(string)
	return ok && b != nil && s == *b
}

// runNames is the indexes in argv of run names a scoped call reads (run show NAME, logs --run=NAME, wait --for run-done NAME),
// and whether the call reads the device's last run without naming it (run show, logs --service/--launcher).
func runNames(argv []string) (at []int, implicit bool, err error) {
	at = []int{}
	if argv[0] == "run" && len(argv) > 1 && slices.Contains(argv, "show") {
		k := slices.Index(argv, "show")
		if k+1 < len(argv) && !strings.HasPrefix(argv[k+1], "-") {
			at = append(at, k+1)
		} else {
			implicit = true
		}
	}
	if argv[0] == "logs" {
		if k := slices.IndexFunc(argv, func(x string) bool { return strings.HasPrefix(x, "--run=") }); k >= 0 {
			at = append(at, k)
		} else if slices.ContainsFunc(argv, func(x string) bool { return strings.HasPrefix(x, "--service=") || x == "--launcher" }) {
			implicit = true
		}
	}
	if argv[0] == "wait" { // every --for, a condition by its own name; after `--` too (a door writes the condition after a label's `--`)
		for k, word := range argv {
			if word != "--for" && !strings.HasPrefix(word, "--for=") {
				continue
			}
			value, named := "", false
			if word == "--for" && k+1 < len(argv) {
				value, named = argv[k+1], true
			}
			if _, known := WaitCondArg(value); !named || !known {
				return nil, false, refused(400, "usage", "a scoped token spells wait --for CONDITION [ARG], the condition by its own name")
			}
			if value == "run-done" && k+2 < len(argv) {
				at = append(at, k+2)
			}
		}
	}
	return at, implicit, nil
}

// lastLine is the last line of a CLI's output, decoded as Python decodes it (errors='replace', stripped).
func lastLine(out []byte) string {
	lines := strings.Split(strings.TrimSpace(replaceInvalid(out)), "\n")
	return lines[len(lines)-1]
}

// replaceInvalid is bytes.decode(errors='replace'): each byte that starts no valid character is U+FFFD.
func replaceInvalid(out []byte) string {
	if utf8.Valid(out) {
		return string(out)
	}
	var b strings.Builder
	for len(out) > 0 {
		r, size := utf8.DecodeRune(out)
		b.WriteRune(r) // RuneError is U+FFFD
		out = out[size:]
	}
	return b.String()
}

// resolveRun is the run NAME means for this call (through the CLI: `run show NAME --json` on the call's device), refused unless
// it was made on that device: the run's own name (pinned: a later `up` cannot change what the call reads).
func resolveRun(ctx context.Context, runs Runs, device *string, name string) (string, error) {
	started := time.Now()
	cmd := []string{"frostline"}
	if device != nil && *device != "" {
		cmd = append(cmd, "--device", *device)
	}
	code, out, err := runs.CLI(ctx, append(cmd, "run", "show", name, "--json"))
	if err != nil {
		return "", err
	}
	r, _ := runjson.DecodeObject([]byte(lastLine(out)))
	var dev any
	readable := false
	if code == 0 && r != nil && runjson.Truthy(r["ok"]) {
		dev, readable = runDevice(ctx, runs, r["path"])
	}
	got := ""
	if readable {
		got = pathBase(r["path"].(string)) //nolint:forcetypeassert // runDevice reads only a text path
	}
	if !readable || !sameDevice(dev, device) || !IsRunName(orDash(got)) {
		// one answer whether the run is missing or another device's, given no sooner: a scoped token learns nothing of the
		// account's other runs from what it is told or when
		_ = sampler.Pause(ctx, refusalPad(time.Since(started), runRefusalStep)) // the refusal stands whether or not the pad ran out
		return "", refused(404, "not-found", fmt.Sprintf("no run %s on this device (frostline run list)", firstRunes(name, 80)))
	}
	return got, nil
}

// refusalPad is how long a refusal waits after spent: to the next whole step, one step at least.
func refusalPad(spent, step time.Duration) time.Duration {
	steps := max(1, math.Ceil(spent.Seconds()/step.Seconds()))
	return time.Duration(steps*float64(step)) - spent
}

func orDash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

// pathBase is os.path.basename(p.rstrip('/')).
func pathBase(p string) string {
	p = strings.TrimRight(p, "/")
	return p[strings.LastIndex(p, "/")+1:]
}

func firstRunes(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

// OwnRuns makes a scoped call read only runs made on its own device (pinned: the token's device; else the device field). A
// named or implicit run (last, --service, --launcher) is resolved and checked, then passed by name. It returns the call's
// words and the resolved run name (resolved false when it names none). An administrator's call, and an empty one, pass as
// they are.
func OwnRuns(ctx context.Context, rec runjson.Object, device *string, argv []string, runs Runs) (out []string, run string, resolved bool, err error) {
	return ownRuns(rec, argv, func(name string) (string, error) { return resolveRun(ctx, runs, device, name) })
}

func ownRuns(rec runjson.Object, argv []string, resolve func(name string) (string, error)) ([]string, string, bool, error) {
	if IsAdmin(rec) || len(argv) == 0 {
		return argv, "", false, nil
	}
	at, implicit, err := runNames(argv)
	if err != nil {
		return nil, "", false, err
	}
	argv = slices.Clone(argv)
	got, resolved := "", false
	for _, k := range at {
		v, isFlag := strings.CutPrefix(argv[k], "--run=")
		if got, err = resolve(v); err != nil {
			return nil, "", false, err
		}
		resolved = true
		if isFlag {
			argv[k] = "--run=" + got
		} else {
			argv[k] = got
		}
	}
	if implicit {
		if got, err = resolve("last"); err != nil {
			return nil, "", false, err
		}
		resolved = true
		if argv[0] == "run" {
			show := slices.Index(argv, "show")
			argv = slices.Insert(argv, show+1, got)
		} else {
			argv = append(argv, "--run="+got)
		}
	}
	return argv, got, resolved, nil
}

// ListLimit is a scoped run list's: it asks the CLI for RunListScan rows (others' are dropped after) and keeps the caller's
// --limit, which it returns (ok false for an administrator's call or any other verb; argv then as it was). A --limit that is
// no number is Python's ValueError (its text).
func ListLimit(rec runjson.Object, argv []string) (out []string, want int, ok bool, err error) {
	if IsAdmin(rec) || len(argv) == 0 || argv[0] != "run" || !slices.Contains(argv, "list") {
		return argv, 0, false, nil
	}
	argv = slices.Clone(argv)
	want = 20
	for j, x := range argv {
		raw, isLimit := strings.CutPrefix(x, "--limit=")
		if !isLimit {
			continue
		}
		n, err := pyIntOfFloat(raw)
		if err != nil {
			return nil, 0, false, err
		}
		want = int(max(1, min(200, n)))
		argv[j] = "--limit=" + strconv.Itoa(RunListScan)
		return argv, want, true, nil
	}
	return slices.Insert(argv, 1, "--limit="+strconv.Itoa(RunListScan)), want, true, nil
}

// pyIntOfFloat is int(float(text)) as a float64 (the caller clamps it), with Python's errors.
func pyIntOfFloat(text string) (float64, error) {
	clean := strings.TrimSpace(text)
	switch strings.ToLower(strings.TrimLeft(clean, "+-")) {
	case "inf", "infinity":
		return 0, errors.New("cannot convert float infinity to integer")
	case "nan":
		return 0, errors.New("cannot convert float NaN to integer")
	}
	f, err := strconv.ParseFloat(underscoresOut(clean), 64)
	switch {
	case clean == "" || strings.ContainsAny(clean, "xXpPnN") || err != nil && !isRangeErr(err):
		return 0, fmt.Errorf("could not convert string to float: %s", pyRepr(text))
	case math.IsInf(f, 0):
		return 0, errors.New("cannot convert float infinity to integer")
	}
	return math.Trunc(f), nil
}

func isRangeErr(err error) bool {
	return errors.Is(err, strconv.ErrRange)
}

// underscoresOut drops the underscores Python's float() allows (each between two digits); any other underscore stays, so the
// parse fails as Python's does.
func underscoresOut(s string) string {
	if !strings.Contains(s, "_") {
		return s
	}
	digit := func(i int) bool { return i >= 0 && i < len(s) && s[i] >= '0' && s[i] <= '9' }
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '_' && digit(i-1) && digit(i+1) {
			continue
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

// AgentRuns answers `run show` and `run list` of a Code Mode call with no scoped token, by the core's rule for an agent
// session's call (custody.go ReachRun; logs_run.go runArg with RunOwnerOnly): it names no run, its last run is its own session
// record's run, else not-found, and its run list is that run or none. cli runs one call and returns its decoded reply.
func AgentRuns(ctx context.Context, argv []string, device *string, cli func(ctx context.Context, argv []string) (jsonValue, error)) (jsonValue, error) {
	show := len(argv) >= 2 && argv[0] == "run" && argv[1] == "show"
	if show && len(argv) > 2 {
		return runjson.Object{"ok": false, "cmd": "run", "error": "permission", "refused_by": "custody", "hint": "run it by its name from a shell",
			"message": "an agent session's call cannot use run NAME: it names a run, which may be another agent session's"}, nil
	}
	last, err := cli(ctx, []string{"run", "show"})
	if err != nil {
		return nil, err
	}
	lastObj, isObj := last.(runjson.Object)
	if isObj && runjson.Truthy(lastObj["ok"]) && !pyEqual(lastObj["found_by"], "this device's last session") { // frostline_runs.resolve
		mine := "this session"
		if device != nil && *device != "" && *device != "solo" {
			mine = "device " + *device
		}
		lastObj = runjson.Object{"ok": false, "cmd": "run", "error": "not-found", "message": mine + " has no run record of its own to read as its last run",
			"next": nextstep.Frostline("run", "list").Said("").Next} // (runs take no phone)
		last = lastObj
	}
	if show || !isObj || !runjson.Truthy(lastObj["ok"]) && !pyEqual(lastObj["error"], "not-found") {
		return last, nil
	}
	var listed any = runjson.Object{"ok": true, "runs": []any{}}
	if runjson.Truthy(lastObj["ok"]) {
		if listed, err = cli(ctx, []string{"run", "list", "--limit=" + strconv.Itoa(RunListScan)}); err != nil {
			return nil, err
		}
	}
	listedObj, isObj := listed.(runjson.Object)
	if !isObj || !runjson.Truthy(listedObj["ok"]) {
		return listed, nil
	}
	rows := []any{}
	for _, x := range iterable(listedObj["runs"]) {
		if row, isRow := x.(runjson.Object); isRow && pyEqual(row["run"], lastObj["run"]) {
			rows = append(rows, row)
		}
	}
	return runjson.Object{"ok": true, "cmd": "run", "runs": rows, "count": len(rows), "next": nextstep.Frostline("run", "show").Said(phoneOf(device)).Next}, nil
}

// phoneOf is the phone that a call named, "" for none.
func phoneOf(device *string) string {
	if device == nil {
		return ""
	}
	return *device
}

// iterable is the items of `x or []`: a list's items, nothing for anything else (an object's keys and a text's characters are
// never objects).
func iterable(v any) []any {
	list, _ := v.([]any)
	return list
}

// FilterOutput is what a scoped token may read of a call's answer: a pinned token's device list is its own devices (review 2
// N12), and a run list the runs made on the call's device, at most want (20 when want is 0). The last line of out is the
// reply; it is rewritten as compact JSON.
func FilterOutput(ctx context.Context, rec runjson.Object, argv []string, device *string, out []byte, want int, runs Runs) []byte {
	if IsAdmin(rec) || len(argv) == 0 {
		return out
	}
	if VerbOf(argv) == "device list" && runjson.Truthy(rec["devices"]) {
		return onlyMyDevices(out, rec["devices"])
	}
	if argv[0] == "run" && slices.Contains(argv, "list") {
		if want == 0 {
			want = 20
		}
		return onlyMyRuns(ctx, out, device, want, runs)
	}
	return out
}

// lastJSON splits a CLI's output into lines and decodes the last.
func lastJSON(out []byte) ([]string, runjson.Object, bool) {
	lines := strings.Split(strings.TrimRight(replaceInvalid(out), "\n"), "\n")
	r, ok := runjson.DecodeObject([]byte(lines[len(lines)-1]))
	return lines, r, ok
}

func withLast(lines []string, r runjson.Object) []byte {
	lines[len(lines)-1] = string(runjson.Encode(r))
	return []byte(strings.Join(lines, "\n"))
}

func filtered(what string) []byte {
	return runjson.Encode(runjson.Object{"ok": false, "error": "filtered", "message": what + " not readable"})
}

func okOf(r runjson.Object) any {
	if v, present := r["ok"]; present {
		return v
	}
	return true
}

// onlyMyRuns is `run list` for a scoped token: the runs made on the call's device, at most limit.
func onlyMyRuns(ctx context.Context, out []byte, device *string, limit int, runs Runs) []byte {
	lines, r, ok := lastJSON(out)
	if !ok {
		return filtered("run list")
	}
	rows := []any{}
	for _, x := range iterable(r["runs"]) {
		row, isRow := x.(runjson.Object)
		if !isRow {
			continue
		}
		if dev, readable := runDevice(ctx, runs, row["path"]); readable && sameDevice(dev, device) {
			rows = append(rows, row)
		}
	}
	rows = rows[:min(limit, len(rows))]
	mine := runjson.Object{"ok": okOf(r), "runs": rows, "count": len(rows)}
	if len(rows) != 0 {
		if name := runjson.Text(rows[0].(runjson.Object)["run"]); name != "" { //nolint:forcetypeassert // the rows above are objects
			mine["next"] = nextstep.Frostline("run", "show", name).Said(phoneOf(device)).Next
		}
	}
	return withLast(lines, mine)
}

// onlyMyDevices is `devices` for a pinned token: its own devices only (review 3 L4: not the box's live count or CPU set either).
func onlyMyDevices(out []byte, devs any) []byte {
	lines, r, ok := lastJSON(out)
	if !ok {
		return filtered("device list")
	}
	if _, types := r["types"].([]any); types {
		return out
	}
	mine := iterable(devs)
	rows := []any{}
	for _, d := range iterable(r["devices"]) {
		row, isRow := d.(runjson.Object)
		if isRow && slices.ContainsFunc(mine, func(dev any) bool { return pyEqual(row["device"], dev) }) {
			rows = append(rows, row)
		}
	}
	return withLast(lines, runjson.Object{"ok": okOf(r), "devices": rows})
}

// pyEqual is Python's == of two decoded JSON scalars (a bool equals the number it stands for); containers are never equal here.
func pyEqual(a, b any) bool {
	if a == nil || b == nil {
		return a == nil && b == nil
	}
	if sa, ok := a.(string); ok {
		sb, isText := b.(string)
		return isText && sa == sb
	}
	fa, aNum := numberOf(a)
	fb, bNum := numberOf(b)
	return aNum && bNum && fa == fb
}

func numberOf(v any) (float64, bool) {
	switch x := v.(type) {
	case bool:
		if x {
			return 1, true
		}
		return 0, true
	case json.Number, int, int64, float64:
		return runjson.Number(x)
	}
	return 0, false
}
