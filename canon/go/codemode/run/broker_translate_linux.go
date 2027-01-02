//go:build linux

package run

import (
	"fmt"
	"path"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
	"frostline/domain/lazyre"
	"frostline/domain/lifecycle"
)

// argKeys are the options each hand-translated op takes (frostline_run.ARG_KEYS): the guest is untrusted.
func argKeys(op string) (string, bool) {
	keys, ok := map[string]string{
		"artifacts": "action id cursor limit range",
		"record":    "action target layers analyze seconds frames scale expectedEnd",
		"tap":       "ref label text x y contains index wait scroll hold_ms set settle frames",
		"type":      "into text submit clear via settle",
		"swipe":     "x1 y1 x2 y2 ms curve fingers hold_ms settle toward", "key": "name count hold_ms settle",
		"wait": "label gone contains still ms timeout or_after for hold",
		"rows": "only diff", "tree": "all compact", "look": "image scale labels only zoom diff allLabels raw now",
		"device_open_url": "url wait noUniversal", "logs": "source tail grep since_last",
		"net_probe": "url timeout", "autopsy": "", "net_status": "",
		"up": "app minutes appearance clearState requires queue", "down": "", "relaunch": "clearState",
		"device_list": "all", "device_rotate": "orientation",
		"device_appearance": "style", "inspect": "",
	}[op]
	return keys, ok
}

func boolKey(key string) bool {
	switch key {
	case "settle", "contains", "clear", "gone", "still", "diff", "all", "compact", "image", "video", "since_last", "native", "raw":
		return true
	}
	return false
}

var (
	keyNameRE = lazyre.New(`^[A-Za-z0-9_+.-]{1,40}$`)
	schemeRE  = lazyre.New(`^[A-Za-z][A-Za-z0-9+.-]*$`)
	refRE     = lazyre.New(`^@?e([1-9][0-9]{0,3})(?:~[sg]([1-9][0-9]{0,15}))?$`)
)

var onlyChoices = []string{"buttons", "fields", "text", "all"} //nolint:gochecknoglobals // a constant list

// pyFloat is str() of a Python float.
func pyFloat(f float64) string { return string(runjson.Float(f)) }

func num(v any, name string, lo, hi float64) (float64, error) {
	if _, isBool := v.(bool); isBool {
		return 0, refuse("%s must be a number", name)
	}
	f, ok := runjson.Number(v)
	if !ok {
		if _, isNum := v.(interface{ String() string }); isNum {
			return 0, refuse("%s must be finite", name)
		}
		return 0, refuse("%s must be a number", name)
	}
	if f < lo {
		return 0, refuse("%s must be >= %s", name, runjson.G(lo))
	}
	if f > hi {
		return 0, refuse("%s must be <= %s", name, runjson.G(hi))
	}
	return f, nil
}

func integer(v any, name string, lo, hi int64) (int64, error) {
	n, ok := runjson.Int(v)
	if !ok {
		return 0, refuse("%s must be an integer", name)
	}
	if n < lo {
		return 0, refuse("%s must be >= %d", name, lo)
	}
	if n > hi {
		return 0, refuse("%s must be <= %d", name, hi)
	}
	return n, nil
}

func text(v any, name string, maxLen int, nonEmpty bool) (string, error) {
	s, ok := v.(string)
	if !ok {
		return "", refuse("%s must be a string", name)
	}
	if nonEmpty && s == "" {
		return "", refuse("%s must not be empty", name)
	}
	if strings.ContainsRune(s, 0) {
		return "", refuse("%s must contain no NUL", name)
	}
	if !utf8.ValidString(s) {
		return "", refuse("%s must be valid Unicode text", name)
	}
	if utf8.RuneCountInString(s) > maxLen {
		return "", refuse("%s exceeds %d chars", name, maxLen)
	}
	return s, nil
}

func flag(args map[string]any, name string) (bool, error) {
	v, has := args[name]
	if !has {
		return false, nil
	}
	b, ok := v.(bool)
	if !ok {
		return false, refuse("%s is true or false", name)
	}
	return b, nil
}

func url(args map[string]any, byteLimit int) (string, error) {
	u, err := text(args["url"], "url", byteLimit, true)
	if err != nil {
		return "", err
	}
	scheme, rest, found := strings.Cut(u, ":")
	bad := !found || rest == "" || !schemeRE.MatchString(scheme) || len(u) > byteLimit
	for _, r := range u {
		if !pyPrintable(r) || unicode.IsSpace(r) {
			bad = true
		}
	}
	if bad {
		return "", refuse("expected a URL with a scheme, no whitespace, and at most %d bytes", byteLimit)
	}
	return u, nil
}

// pyPrintable is Python's str.isprintable for one character.
func pyPrintable(r rune) bool {
	if r == ' ' {
		return true
	}
	if unicode.IsSpace(r) || unicode.In(r, unicode.Cc, unicode.Cf, unicode.Cs, unicode.Co, unicode.Zl, unicode.Zp, unicode.Zs) {
		return false
	}
	return unicode.IsPrint(r) || unicode.IsGraphic(r)
}

// printable is Python's str.isprintable.
func printable(s string) bool {
	for _, r := range s {
		if !pyPrintable(r) {
			return false
		}
	}
	return true
}

// isRef is frostline_look.is_ref: @eN, optionally ~sGEN or ~gGEN.
func isRef(x string) bool { return refRE.MatchString(strings.TrimSpace(x)) }

// normRef is frostline_look.norm_ref: @eN or @eN~sGEN.
func normRef(x string) string {
	m := refRE.FindStringSubmatch(strings.TrimSpace(x))
	if m == nil {
		return x
	}
	n, _ := strconv.Atoi(m[1])
	if m[2] != "" {
		g, _ := strconv.ParseInt(m[2], 10, 64)
		return fmt.Sprintf("@e%d~s%d", n, g)
	}
	return fmt.Sprintf("@e%d", n)
}

// waitForWords is d.wait({for}) as wait --for's words: a WaitCondition, or ["run-done", NAME] or ["file", PATH].
func waitForWords(value any) ([]string, error) {
	plain := runverbs.WaitConditionNames()
	if s, ok := value.(string); ok && slices.Contains(plain, s) {
		return []string{s}, nil
	}
	if pair, ok := value.([]any); ok && len(pair) == 2 {
		kind, _ := pair[0].(string)
		arg, isText := pair[1].(string)
		if (kind == "run-done" || kind == "file") && isText && arg != "" && utf8.RuneCountInString(arg) <= 4096 && printable(arg) && arg[0] != '-' {
			return []string{kind, arg}, nil
		}
	}
	quoted := make([]string, len(plain))
	for i, name := range plain {
		quoted[i] = strconv.Quote(name)
	}
	return nil, &waitForError{message: fmt.Sprintf("d.wait({for}) names no condition (%s). for is one of %s, "+
		`["run-done", NAME] or ["file", PATH] (not starting with -); a label is d.wait({label})`, clipRunes(pyRepr(value), 80), strings.Join(quoted, ", "))}
}

type waitForError struct{ message string }

func (e *waitForError) Error() string { return e.message }

// pyRepr is Python's repr of a decoded JSON value, for messages.
func pyRepr(v any) string {
	switch x := v.(type) {
	case string:
		return "'" + strings.ReplaceAll(x, "'", `\'`) + "'"
	case []any:
		parts := make([]string, len(x))
		for i, item := range x {
			parts[i] = pyRepr(item)
		}
		return "[" + strings.Join(parts, ", ") + "]"
	case map[string]any:
		keys := joinKeys(x)
		parts := make([]string, len(keys))
		for i, k := range keys {
			parts[i] = pyRepr(k) + ": " + pyRepr(x[k])
		}
		return "{" + strings.Join(parts, ", ") + "}"
	}
	return pyStr(v)
}

// translate validates a hand-translated op and its args: (cli argv, trace target, reply kind) (Broker._translate).
func (b *Broker) translate(s *step, op string, isText bool, raw any) ([]string, string, string, error) {
	keys, known := argKeys(op)
	if !isText || !known {
		return nil, "", "", malformed("operation is not allowed by the run broker")
	}
	args, ok := raw.(map[string]any)
	if !ok {
		return nil, "", "", typedArgs(op, "its argument is not an object")
	}
	allowed := strings.Fields(keys)
	var unknown []string
	for _, k := range joinKeys(args) {
		if !slices.Contains(allowed, k) {
			unknown = append(unknown, runverbs.ShownKey(k))
		}
	}
	if len(unknown) > 0 {
		unknown = unknown[:min(4, len(unknown))]
		return nil, "", "", typedArgs(op, "does not take "+strings.Join(unknown, ", "), unknown...)
	}
	for k, v := range args {
		if _, isBool := v.(bool); boolKey(k) && !isBool {
			return nil, "", "", refuse("boolean option must be true or false")
		}
	}
	switch op {
	case "tap":
		return translateTap(args)
	case "type":
		return translateType(args)
	case "swipe":
		return translateSwipe(args)
	case "key":
		name, err := text(args["name"], "name", 40, true)
		if err != nil {
			return nil, "", "", err
		}
		if !keyNameRE.MatchString(name) || strings.HasPrefix(name, "-") {
			return nil, "", "", refuse("invalid key name %s", pyRepr(name))
		}
		argv := []string{"key", name}
		if args["count"] != nil {
			n, err := integer(args["count"], "count", 1, 50)
			if err != nil {
				return nil, "", "", err
			}
			argv = append(argv, "--count", strconv.FormatInt(n, 10))
		}
		if args["hold_ms"] != nil {
			n, err := integer(args["hold_ms"], "hold_ms", 1, 60000)
			if err != nil {
				return nil, "", "", err
			}
			argv = append(argv, "--hold-ms", strconv.FormatInt(n, 10))
		}
		return argv, name, "action", nil
	case "wait":
		return translateWait(args)
	case "rows":
		only := any("all")
		if v, has := args["only"]; has {
			only = v
		}
		choice, err := text(only, "only", 16, true)
		if err != nil {
			return nil, "", "", err
		}
		if !slices.Contains(onlyChoices, choice) {
			return nil, "", "", refuse("only must be one of %s", strings.Join(onlyChoices, ", "))
		}
		return []string{"look", "--only", choice}, choice, "rows", nil
	case "tree":
		return []string{"look", "--raw"}, "tree", "read", nil
	case "look":
		return translateLook(args)
	case "up":
		return translateUp(args)
	case "down":
		return []string{"down"}, "", "device", nil
	case "relaunch":
		clearState, err := flag(args, "clearState")
		if err != nil {
			return nil, "", "", err
		}
		argv := []string{"relaunch"}
		if clearState {
			argv = append(argv, "--clear-state")
		}
		return argv, "", "device", nil
	case "device_list":
		all, err := flag(args, "all")
		if err != nil {
			return nil, "", "", err
		}
		argv := []string{"device", "list"}
		if all {
			argv = append(argv, "--all")
		}
		return argv, "", "device", nil
	case "device_rotate":
		orientation, _ := args["orientation"].(string)
		if !slices.Contains([]string{"portrait", "upside-down", "landscape-left", "landscape-right", "face-up", "face-down"}, orientation) {
			return nil, "", "", refuse("invalid device orientation")
		}
		return []string{"device", "rotate", orientation}, "", "device", nil
	case "device_appearance":
		style, _ := args["style"].(string)
		if style != "light" && style != "dark" {
			return nil, "", "", refuse("appearance must be light or dark")
		}
		return []string{"device", "appearance", style}, "", "device", nil
	case "inspect":
		return []string{"status"}, "", "device", nil
	case "device_open_url":
		u, err := url(args, 4096)
		if err != nil {
			return nil, "", "", err
		}
		argv := []string{"device", "open-url"}
		if has(args, "wait") {
			w, refused := num(args["wait"], "wait", 0.1, 20)
			if refused != nil {
				return nil, "", "", refused
			}
			argv = append(argv, "--wait", runjson.G(w))
		}
		noUniversal, err := flag(args, "noUniversal")
		if err != nil {
			return nil, "", "", err
		}
		if noUniversal {
			argv = append(argv, "--no-universal")
		}
		return append(argv, u), "", "action", nil
	case "net_probe":
		u, err := url(args, 300)
		if err != nil {
			return nil, "", "", err
		}
		if has(args, "timeout") {
			if _, err := num(args["timeout"], "timeout", 0.1, 12); err != nil {
				return nil, "", "", err
			}
		}
		return []string{"net", "probe", u}, "", "read", nil
	case "net_status":
		return []string{"net", "status"}, "", "read", nil
	case "autopsy":
		return []string{"autopsy"}, "", "read", nil
	case "logs":
		return b.translateLogs(s, args)
	}
	return nil, "", "", refuse("operation %s is not allowed by the run broker", pyRepr(op))
}

func translateTap(args map[string]any) ([]string, string, string, error) {
	var hold []string
	if args["hold_ms"] != nil {
		n, err := integer(args["hold_ms"], "hold_ms", 1, 10000)
		if err != nil {
			return nil, "", "", err
		}
		hold = []string{"--hold-ms", strconv.FormatInt(n, 10)}
	}
	if args["frames"] != nil {
		n, err := integer(args["frames"], "frames", 1, 24) // the core says what one sheet takes
		if err != nil {
			return nil, "", "", err
		}
		hold = append(hold, "--frames", strconv.FormatInt(n, 10))
	}
	if args["set"] != nil {
		values, many := args["set"].([]any)
		if !many {
			values = []any{args["set"]}
		}
		if len(values) == 0 || len(values) > 16 {
			return nil, "", "", refuse("set must be a value, or an array with one for each of a picker's wheels (1..16)")
		}
		for _, value := range values {
			v, err := text(value, "set", 200, true)
			if err != nil {
				return nil, "", "", err
			}
			hold = append(hold, "--set="+v)
		}
	}
	common := func(argv []string, scroll bool) ([]string, error) {
		if runjson.Truthy(args["contains"]) {
			argv = append(argv, "--contains")
		}
		if args["index"] != nil {
			n, err := integer(args["index"], "index", 0, 500)
			if err != nil {
				return nil, err
			}
			argv = append(argv, "--index", strconv.FormatInt(n, 10))
		}
		if args["wait"] != nil {
			w, err := num(args["wait"], "wait", 0, 120)
			if err != nil {
				return nil, err
			}
			argv = append(argv, "--wait", pyFloat(w))
		}
		if scroll && args["scroll"] != nil {
			n, err := integer(args["scroll"], "scroll", 0, 50)
			if err != nil {
				return nil, err
			}
			argv = append(argv, "--scroll", strconv.FormatInt(n, 10))
		}
		return append(argv, hold...), nil
	}
	switch {
	case args["ref"] != nil:
		ref, err := text(args["ref"], "ref", 32, true)
		if err != nil {
			return nil, "", "", err
		}
		if !isRef(ref) {
			return nil, "", "", refuse("invalid ref %s", pyRepr(ref))
		}
		return append([]string{"tap", normRef(ref)}, hold...), ref, "action", nil
	case args["text"] != nil:
		t, err := text(args["text"], "text", 256, true)
		if err != nil {
			return nil, "", "", err
		}
		argv, err := common([]string{"tap", "--text=" + t}, false)
		return argv, "", "action", err
	case args["label"] != nil:
		label, err := text(args["label"], "label", 256, true)
		if err != nil {
			return nil, "", "", err
		}
		if args["set"] != nil { // a wheel is named by what it shows, and that may read as a number: the command line takes such a label as --text
			argv, refused := common([]string{"tap", "--text=" + label}, true)
			return argv, label, "action", refused
		}
		argv, err := common([]string{"tap"}, true)
		if err != nil {
			return nil, "", "", err
		}
		return append(argv, "--", label), clipRunes(label, 40), "action", nil
	case args["x"] != nil && args["y"] != nil:
		x, err := num(args["x"], "x", 0, 4000)
		if err != nil {
			return nil, "", "", err
		}
		y, err := num(args["y"], "y", 0, 4000)
		if err != nil {
			return nil, "", "", err
		}
		return append([]string{"tap", pyFloat(x), pyFloat(y)}, hold...), runjson.G(x) + "," + runjson.G(y), "action", nil
	}
	return nil, "", "", refuse("tap needs (x, y), ref, or label")
}

func translateType(args map[string]any) ([]string, string, string, error) {
	t, err := text(args["text"], "text", 8192, false)
	if err != nil {
		return nil, "", "", err
	}
	argv := []string{"type"}
	target := ""
	if args["into"] != nil {
		if target, err = text(args["into"], "into", 256, true); err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--into="+target)
	}
	if args["submit"] != nil {
		sub, err := text(args["submit"], "submit", 40, true)
		if err != nil {
			return nil, "", "", err
		}
		if !keyNameRE.MatchString(sub) {
			return nil, "", "", refuse("invalid submit key %s", pyRepr(sub))
		}
		argv = append(argv, "--submit="+sub)
	}
	if runjson.Truthy(args["clear"]) {
		argv = append(argv, "--clear")
	}
	if args["via"] != nil {
		via, err := text(args["via"], "via", 16, true)
		if err != nil {
			return nil, "", "", err
		}
		if via != "hid" && via != "text" {
			return nil, "", "", refuse("via must be hid or text")
		}
		argv = append(argv, "--via", via)
	}
	if target == "" {
		target = "<focused>"
	}
	return append(argv, "--", t), clipRunes(target, 40), "action", nil
}

func translateSwipe(args map[string]any) ([]string, string, string, error) {
	if raw, given := args["toward"]; given {
		toward, _ := raw.(string)
		if !slices.Contains([]string{"up", "down", "left", "right"}, toward) {
			return nil, "", "", refuse("toward is up, down, left or right")
		}
		for _, name := range []string{"x1", "y1", "x2", "y2", "ms", "curve", "hold_ms"} {
			if args[name] != nil {
				return nil, "", "", refuse("toward goes through the middle of the screen by itself: no %s with it", name)
			}
		}
		argv := []string{"swipe", "--toward", toward}
		if args["fingers"] != nil {
			n, err := integer(args["fingers"], "fingers", 2, 3)
			if err != nil {
				return nil, "", "", err
			}
			argv = append(argv, "--fingers", strconv.FormatInt(n, 10))
		}
		return argv, toward, "action", nil
	}
	var points [4]float64
	for i, name := range []string{"x1", "y1", "x2", "y2"} {
		f, err := num(args[name], name, 0, 4000)
		if err != nil {
			return nil, "", "", err
		}
		points[i] = f
	}
	ms := int64(300)
	if args["ms"] != nil {
		n, err := integer(args["ms"], "ms", 16, 60000)
		if err != nil {
			return nil, "", "", err
		}
		ms = n
	}
	argv := []string{"swipe", pyFloat(points[0]), pyFloat(points[1]), pyFloat(points[2]), pyFloat(points[3]), strconv.FormatInt(ms, 10)}
	if args["curve"] != nil {
		curve, err := text(args["curve"], "curve", 16, true)
		if err != nil {
			return nil, "", "", err
		}
		if curve != "linear" && curve != "ease" && curve != "pan" {
			return nil, "", "", refuse("curve must be linear, ease or pan")
		}
		argv = append(argv, "--curve", curve)
	}
	if args["fingers"] != nil {
		n, err := integer(args["fingers"], "fingers", 2, 3)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--fingers", strconv.FormatInt(n, 10))
	}
	if args["hold_ms"] != nil {
		n, err := integer(args["hold_ms"], "hold_ms", 1, 60000)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--hold-ms", strconv.FormatInt(n, 10))
	}
	target := runjson.G(points[0]) + "," + runjson.G(points[1]) + "->" + runjson.G(points[2]) + "," + runjson.G(points[3])
	return argv, target, "action", nil
}

func translateWait(args map[string]any) ([]string, string, string, error) {
	if forValue, has := args["for"]; has {
		var hold []string
		if args["hold"] != nil {
			h, err := num(args["hold"], "hold", 0, MaxTimeoutS)
			if err != nil {
				return nil, "", "", err
			}
			hold = []string{"--hold", runjson.G(h)}
		}
		if hold != nil && forValue != "quiet" {
			return nil, "", "", refuse("hold goes with for: \"quiet\"")
		}
		words, err := waitForWords(forValue)
		if err != nil {
			return nil, "", "", err
		}
		timeout, err := num(args["timeout"], "timeout", 0, MaxTimeoutS)
		if err != nil {
			return nil, "", "", err
		}
		argv := slices.Concat([]string{"wait", "--for"}, words, hold, []string{"--timeout", runjson.G(timeout)})
		return argv, "for", "wait", nil
	}
	if runjson.Truthy(args["still"]) {
		ms := int64(1000)
		if args["ms"] != nil {
			n, err := integer(args["ms"], "ms", 50, 60000)
			if err != nil {
				return nil, "", "", err
			}
			ms = n
		}
		timeout := 15.0
		if args["timeout"] != nil {
			f, err := num(args["timeout"], "timeout", 0.5, 300)
			if err != nil {
				return nil, "", "", err
			}
			timeout = f
		}
		target := fmt.Sprintf("still:%dms", ms)
		if args["or_after"] != nil {
			limit, err := num(args["or_after"], "or_after", 0.001, 60)
			if err != nil {
				return nil, "", "", err
			}
			return []string{"wait", "--still", "--ms", fmt.Sprintf("app:%dms", ms), "--or-after", fmt.Sprintf("app:%.3fs", limit)}, target, "wait", nil
		}
		timeoutText := "15"
		if args["timeout"] != nil {
			timeoutText = pyFloat(timeout)
		}
		return []string{"wait", "--still", "--ms", strconv.FormatInt(ms, 10), "--timeout", timeoutText}, target, "wait", nil
	}
	if _, has := args["or_after"]; has {
		return nil, "", "", refuse("or_after requires still")
	}
	label, err := text(args["label"], "label", 256, true)
	if err != nil {
		return nil, "", "", err
	}
	argv := []string{"wait"}
	if runjson.Truthy(args["gone"]) {
		argv = append(argv, "--gone")
	}
	if runjson.Truthy(args["contains"]) {
		argv = append(argv, "--contains")
	}
	if runjson.Truthy(args["new"]) {
		argv = append(argv, "--new")
	}
	if args["timeout"] != nil {
		f, err := num(args["timeout"], "timeout", 0, 300)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--timeout", pyFloat(f))
	}
	target := clipRunes(label, 36)
	if runjson.Truthy(args["gone"]) {
		target = "gone:" + target
	}
	return append(argv, "--", label), target, "wait", nil
}

func translateLook(args map[string]any) ([]string, string, string, error) {
	argv := []string{"look"}
	zoom, hasZoom := args["zoom"]
	hasZoom = hasZoom && zoom != nil
	chosen := 0
	for _, on := range []bool{runjson.Truthy(args["image"]), runjson.Truthy(args["diff"]), hasZoom} {
		if on {
			chosen++
		}
	}
	if chosen > 1 {
		return nil, "", "", refuse("choose one of image, zoom and diff")
	}
	if hasZoom {
		if box, ok := zoom.(map[string]any); ok && len(box) == 4 && hasKeys(box, "x", "y", "w", "h") {
			parts := make([]string, 4)
			for i, key := range []string{"x", "y", "w", "h"} {
				lo := 0.001
				if key == "x" || key == "y" {
					lo = -4000
				}
				f, err := num(box[key], key, lo, 4000)
				if err != nil {
					return nil, "", "", err
				}
				parts[i] = runjson.G(f)
			}
			zoom = strings.Join(parts, ",")
		}
		z, err := text(zoom, "zoom", 256, true)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--zoom="+z)
	}
	switch {
	case args["only"] != nil:
		only, err := text(args["only"], "only", 16, true)
		if err != nil {
			return nil, "", "", err
		}
		if !slices.Contains(onlyChoices, only) {
			return nil, "", "", refuse("only must be one of %s", strings.Join(onlyChoices, ", "))
		}
		argv = append(argv, "--only", only)
	case runjson.Truthy(args["allLabels"]):
		argv = append(argv, "--all-labels")
	case args["labels"] != nil:
		n, err := integer(args["labels"], "labels", 0, 200)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--labels", strconv.FormatInt(n, 10))
	}
	if runjson.Truthy(args["raw"]) {
		argv = append(argv, "--raw")
	}
	if runjson.Truthy(args["now"]) {
		argv = append(argv, "--now")
	}
	target := "look"
	if only, ok := args["only"].(string); ok && only != "" {
		target = only
	}
	return argv, target, "look", nil
}

// refuseAppPath answers an app that is no name. For a path it says the two steps that open it, ready to be used.
func refuseAppPath(app string) error {
	const starts = "up starts an added app by its name (d.app.list() has them)"
	name := strings.TrimSuffix(path.Base(app), ".app")
	if !strings.HasSuffix(app, ".app") || strings.HasPrefix(app, "-") || !printable(app) || lifecycle.AppNameError(name) != "" {
		return refuse(starts)
	}
	return refuse("up takes the name of an added app, not a path. Add the build first, in a shell: frostline app add %s   then d.up({app: %q})", lifecycle.ShellQuote(app), name)
}

const maxAppName = 129

func translateUp(args map[string]any) ([]string, string, string, error) {
	if given, _ := args["app"].(string); len(given) > maxAppName && strings.Contains(given, "/") { // no command here: one that is cut is worse than none
		return nil, "", "", refuse("up takes the name of an added app, not a path: add the build first (frostline app add, in a shell), then start it by its name")
	}
	app, err := text(args["app"], "app", maxAppName, true)
	if err != nil {
		return nil, "", "", err
	}
	if !strings.Contains(app, "/") { // Demo.app is Demo: with the ending the word would be the folder of that name here, which no script brings along
		app = strings.TrimSuffix(app, ".app")
	}
	// the names that `app add` gives, "My App" too; build/Demo.app is a path, not a member's app
	if lifecycle.AppNameError(app) != "" || !printable(app) || strings.HasSuffix(app, ".app") {
		return nil, "", "", refuseAppPath(app)
	}
	argv := []string{"up"}
	if has(args, "minutes") {
		n, refused := integer(args["minutes"], "minutes", 1, 1440)
		if refused != nil {
			return nil, "", "", refused
		}
		argv = append(argv, "--minutes", strconv.FormatInt(n, 10))
	}
	if has(args, "appearance") {
		look, _ := args["appearance"].(string)
		if look != "light" && look != "dark" {
			return nil, "", "", refuse("appearance must be light or dark")
		}
		argv = append(argv, "--appearance", look)
	}
	clearState, err := flag(args, "clearState")
	if err != nil {
		return nil, "", "", err
	}
	if clearState {
		argv = append(argv, "--clear-state")
	}
	if has(args, "queue") {
		name := fmt.Sprintf("queue (seconds; a call has %d s and keeps 60 for the launch: wait longer with the CLI's up --queue)", MaxCallS)
		n, err := integer(args["queue"], name, 1, MaxCallS-60)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--queue", strconv.FormatInt(n, 10))
	}
	if has(args, "requires") {
		r, err := text(args["requires"], "requires", 1024, true)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--requires", r)
	}
	return append(argv, app), "", "device", nil
}

func (b *Broker) translateLogs(s *step, args map[string]any) ([]string, string, string, error) {
	source := any("js")
	if v, has := args["source"]; has {
		source = v
	}
	src, err := text(source, "source", 16, true)
	if err != nil {
		return nil, "", "", err
	}
	if src != "js" && src != "native" && src != "app-stdout" {
		return nil, "", "", refuse("logs source must be js, native, or app-stdout")
	}
	tail := any(int64(runLogLines))
	if v, has := args["tail"]; has {
		tail = v
	}
	n, err := integer(tail, "tail", 1, runLogLines)
	if err != nil {
		return nil, "", "", err
	}
	argv := []string{"logs", "--" + src, "--tail", strconv.FormatInt(n, 10)}
	if has(args, "grep") {
		g, err := text(args["grep"], "grep", 256, true)
		if err != nil {
			return nil, "", "", err
		}
		argv = append(argv, "--grep="+g)
	}
	cursor := ""
	if runjson.Truthy(args["since_last"]) {
		b.mu.Lock()
		cursor = b.logCursors[cursorKey(s.c, src)]
		b.mu.Unlock()
	}
	return append(argv, "--broker-window="+cursor), src, "logs", nil
}

func cursorKey(c *call, source string) string {
	if c == nil || c.cursor == "" {
		return "None:" + source
	}
	return c.cursor + ":" + source
}

// typedDirect adapts a typed method's arguments to its hand-translated handler (Broker._typed_direct); nil when it has none.
func typedDirect(spec *runverbs.Ordered, args map[string]any) (*directCall, error) {
	args = runjson.Clone(args).(map[string]any) //nolint:forcetypeassert // a clone of an object is an object
	expect := func() (map[string]any, error) {
		raw, _ := args["expect"].(map[string]any)
		delete(args, "expect")
		return runverbs.ConditionFlags(raw, "expect-"), nil
	}
	if direct := spec.Text("direct"); direct == "swipe" {
		flags, err := expect()
		if err != nil {
			return nil, err
		}
		return &directCall{op: "swipe", args: runverbs.Rename(args, map[string]string{"holdMs": "hold_ms"}), repeat: 1, expect: flags}, nil
	} else if direct != "" {
		return &directCall{op: direct, args: args, repeat: 1, expect: map[string]any{}}, nil
	}
	switch spec.Text("custom") {
	case "look":
		return &directCall{op: "look", args: args, repeat: 1, expect: map[string]any{}}, nil
	case "wait":
		return &directCall{op: "wait", args: runverbs.Rename(args, map[string]string{"orAfter": "or_after"}), repeat: 1, expect: map[string]any{}}, nil
	case "logs":
		return &directCall{op: "logs", args: runverbs.Rename(args, map[string]string{"sinceLast": "since_last"}), repeat: 1, expect: map[string]any{}}, nil
	case "key":
		flags, err := expect()
		if err != nil {
			return nil, err
		}
		return &directCall{op: "key", args: runverbs.Rename(args, map[string]string{"holdMs": "hold_ms"}), repeat: 1, expect: flags}, nil
	case "type":
		flags, err := expect()
		if err != nil {
			return nil, err
		}
		if submit, isBool := args["submit"].(bool); isBool {
			delete(args, "submit")
			if submit {
				args["submit"] = "return"
			}
		}
		return &directCall{op: "type", args: args, repeat: 1, expect: flags}, nil
	case "tap":
		return tapDirect(args, expect)
	}
	return nil, nil //nolint:nilnil // no direct handler: the method is a route or a custom call (Python's None)
}

func tapDirect(args map[string]any, expect func() (map[string]any, error)) (*directCall, error) {
	target := args["target"]
	delete(args, "target")
	count := any(int64(1))
	if v, has := args["count"]; has {
		count = v
		delete(args, "count")
	}
	n, err := integer(count, "count", 1, 10)
	if err != nil {
		return nil, err
	}
	flags, err := expect()
	if err != nil {
		return nil, err
	}
	args = runverbs.Rename(args, map[string]string{"holdMs": "hold_ms"})
	picked := map[string]any{}
	switch t := target.(type) {
	case string:
		if isRef(t) {
			picked["ref"] = t
		} else {
			picked["label"] = t
		}
	case map[string]any:
		picked = t
	}
	if has(picked, "text") || has(picked, "id") {
		if has(picked, "text") {
			picked = map[string]any{"text": picked["text"]}
		} else {
			picked = map[string]any{"label": picked["id"]}
		}
	}
	if !has(picked, "label") && !has(picked, "text") && (has(args, "contains") || has(args, "index") || has(args, "wait") || has(args, "scroll")) {
		return nil, refuse("contains, index, wait and scroll require a label, ID or visible text")
	}
	out := merged(picked, args)
	return &directCall{op: "tap", args: out, repeat: int(n), expect: flags}, nil
}

// directOptions splits a direct method's arguments: those its hand translation takes, and {flag: value} of its other options.
func directOptions(spec *runverbs.Ordered, op string, args map[string]any) (kept, flags map[string]any) {
	keys, _ := argKeys(op)
	taken := strings.Fields(keys)
	var named runverbs.RouteSpec
	if options, ok := spec.Object("options"); ok {
		for _, key := range options.Keys() {
			if flagName := options.Text(key); flagName != "" && has(args, key) && !slices.Contains(taken, key) {
				named.Options = append(named.Options, runverbs.KeyFlag{Key: key, Flag: flagName})
			}
		}
	}
	kept = map[string]any{}
	for key, value := range args {
		if !slices.ContainsFunc(named.Options, func(o runverbs.KeyFlag) bool { return o.Key == key }) {
			kept[key] = value
		}
	}
	routed := runverbs.RouteArgs(named, args)
	flags, _ = routed["flags"].(map[string]any)
	if flags == nil {
		flags = map[string]any{}
	}
	return kept, flags
}

// withExpect puts an action's --expect-* options after its verb (frostline_run._with_expect).
func withExpect(argv []string, flags map[string]any) ([]string, error) {
	if len(flags) == 0 {
		return argv, nil
	}
	kinds := runpolicy.ExpectOpts(argv[0])
	var opts []string
	for _, key := range joinKeys(flags) {
		kind, known := "", false
		for _, k := range kinds {
			if k.Flag == "--"+key {
				kind, known = k.Kind, true
			}
		}
		if !known {
			var taken []string
			for _, k := range kinds {
				if strings.HasPrefix(k.Flag, "--expect-") {
					taken = append(taken, k.Flag[9:])
				}
			}
			short := key[min(7, len(key)):]
			return nil, refuse("%s takes expect {%s}; for %s call d.expect({%s}) after it", argv[0], strings.Join(taken, ", "), short, short)
		}
		more, _, err := runverbs.AppendFlag("--"+key, kind, flags[key], runverbs.Area{Root: "."}, opts)
		if err != nil {
			return nil, err
		}
		opts = more
	}
	return slices.Concat(argv[:1], opts, argv[1:]), nil
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	return keys
}
