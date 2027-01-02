package runverbs

import (
	"slices"
	"strings"
	"sync"
	"unicode/utf8"

	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/domain/lazyre"
)

// projectMax is the most a projected reply may be (as json.dumps writes it); a larger one keeps its verdict only.
const projectMax = 64 * 1024

// resultFields is RESULT_FIELDS: the reply fields a script may read.
var resultFields = sync.OnceValue(func() map[string]bool { //nolint:gochecknoglobals // a constant set, built once
	fields := map[string]bool{}
	for _, name := range strings.Fields(`
ok error message cmd state session device profile devices owner app apps name version title bundle_id count
live running launch_failure remaining_s ready_by app_alive supervisor_alive runtime_stopped cleanup_verified cleanup stopped
shutdown_resources generation relaunch_s boot phases ui format out files frames summary processes role threads
pid pids stats fps cpu memory rss elapsed_s wall_ms render_ms w h scale native orientation interface followed
appearance applied_scenes settled changed effect effect_observed steps results supported present_ns
labels labels_total system_sheet rows rows_total nodes tree screen diff baseline verdict blank_pct dominant_colour
hits found matches label x y c confidence text language logs lines cursor source size bytes status
run runs disk reclaimable planned before after limits down detail checks next ports forwards address host port
forward_down id reach target_health target_checked_at localhost_mapped localhost_why ended ended_at
url loopback registered build added removed targets report archive diagnostic pass failed tests passed skipped
available result docs verbs examples content plan warnings anomalies truncated
changed_vs_last gen refs partial frozen frame index expected first_unmet presented snapshots snapshot quota action posture
applied shift served misses moves values samples stutters missed missed_frames layers samples_total target_fps
limits report steps summary analysis proof saved renamed replaced files bytes
on t_start time_scale timeline t hitch_count hitches t_s gap_ms span_s period_ms app_fps missed_total element
element_held_frames time_base cx cy opacity sx sy angle distance duration_ms duration_s overshoot_pct residual_rms
outputs n target accepted phase available why clock clock_why state ready_by profile root sha256 subject image_attached image_reason image_bounds image_scale image_error
met step waited_app_ms timeout_s timeout_default slow parent paused_ms waited_ms method copied not_copied recent_writes_may_be_missing ends
types default release kit_content source_offer mode capabilities unsupported host_tools leftover clean unused background
seconds display total_rss_mb total_cpu_pct time_note app_note kit times end calls limits_hit limits_note server_died note app_exit
size_mb screenshots ips ui_tree
free why_busy holders last mine started_by started ends_by waits_for
`) {
		fields[name] = true
	}
	return fields
})

// pySpace is Python's \s in a character class: Unicode white space.
const pySpace = `\t\n\v\f\r\x{1c}-\x{1f}\x{85}\p{Z}`

var (
	privateKey = lazyre.New(`(?i)(^|[_-])(secret|password|token|authorization|credential|env|cookie|argv|path)([_-]|$)`) //nolint:gochecknoglobals // a compiled constant
	// urlAt and sensitiveAt match at the start of the text; the word boundary before them is checked by pySub.
	urlAt       = lazyre.New(`^(?i)[a-z][a-z0-9+.-]{1,20}://[^` + pySpace + `<>]+`)                                                              //nolint:gochecknoglobals // a compiled constant
	sensitiveAt = lazyre.New(`^(?i)(?:token|secret|password|authorization|cookie)[` + pySpace + `]*[:=][` + pySpace + `]*[^` + pySpace + `,;]+`) //nolint:gochecknoglobals // a compiled constant
)

// pySub is re.sub(r'\b' + pattern, repl, text) with Python's Unicode word boundary (Go's \b is ASCII only): a match may start
// only where the character before is no word character (every pattern here starts with a letter).
func pySub(at *lazyre.Regexp, text, repl string) string {
	var out strings.Builder
	prev := rune(-1)
	for i := 0; i < len(text); {
		if prev < 0 || !nextWordRune(prev) {
			if loc := at.FindStringIndex(text[i:]); len(loc) == 2 && loc[1] > 0 {
				out.WriteString(repl)
				last, _ := utf8.DecodeLastRuneInString(text[i : i+loc[1]])
				prev = last
				i += loc[1]
				continue
			}
		}
		r, size := utf8.DecodeRuneInString(text[i:])
		out.WriteString(text[i : i+size])
		prev = r
		i += size
	}
	return out.String()
}

// adminOnlyHintFlags are options a hint may not name for a script (frostline_run_verbs.ADMIN_ONLY_HINT_FLAGS).
func adminOnlyHintFlags() []string { return []string{"--lab-validation"} }

// safeWay says that the part of a next step under key names no admin-only flag; any other key passes.
func safeWay(key string, item any) bool {
	switch key {
	case "next", "hint":
		return safeHint(item)
	case "or":
		others, _ := item.([]any)
		return !slices.ContainsFunc(others, func(other any) bool { return !safeHint(other) })
	}
	return true
}

// safeHint is frostline_run_verbs.safe_next: a text that names no admin-only hint flag (anything but text passes).
func safeHint(hint any) bool {
	text, ok := hint.(string)
	if !ok {
		return true
	}
	for _, flag := range adminOnlyHintFlags() {
		if strings.Contains(text, flag) {
			return false
		}
	}
	return true
}

func hostPath(text string) bool {
	for _, prefix := range []string{"/home/", "/var/", "/tmp/", "/opt/", "/run/", "/etc/", "/proc/", "/sys/"} {
		if strings.HasPrefix(text, prefix) {
			return true
		}
	}
	return false
}

// clean is one value of a projection, depth levels deep at most: objects and lists cut to maxItems (an object's members in
// sorted order, where Python keeps the reply's own), keys to 80 characters, text to 1024 with host paths, credentials and URLs
// hidden; anything but JSON's scalars is null.
func clean(node any, depth int) any {
	return cleanWith(node, depth, privateKey.MatchString, func(v string) string {
		if hostPath(v) {
			return "[artifact path]"
		}
		return pySub(urlAt, pySub(sensitiveAt, firstRunes(v, 1024), "[redacted]"), "[url]")
	})
}

// cleanWith is clean with other rules for the members it drops by their name and for texts.
func cleanWith(node any, depth int, private func(string) bool, text func(string) string) any {
	if depth == 0 {
		return nil
	}
	switch v := node.(type) {
	case runjson.Object:
		out := runjson.Object{}
		keys := sortedKeys(v)
		keys = keys[:min(len(keys), maxItems)]
		for _, key := range keys {
			item := v[key]
			if key == "png_b64" || key == "_images" || !safeWay(key, item) || private(key) {
				continue
			}
			out[firstRunes(key, 80)] = cleanWith(item, depth-1, private, text)
		}
		return out
	case []any:
		out := make([]any, 0, min(len(v), maxItems))
		for _, item := range v[:min(len(v), maxItems)] {
			out = append(out, cleanWith(item, depth-1, private, text))
		}
		return out
	case string:
		return text(v)
	case bool:
		return v
	}
	if isNumber(node) {
		return node
	}
	return nil
}

func firstRunes(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

// pythonSize is len(json.dumps(v, ensure_ascii=False).encode()).
func pythonSize(v any) int {
	record, err := codemode.ParseRecord(runjson.Encode(v))
	if err != nil {
		return runjson.Size(v)
	}
	return len(record.JSON(codemode.JSONStyle{}))
}

// verbReplyFields are fields one verb's reply may pass to a script beyond RESULT_FIELDS, each reviewed for what its value is
// : a generic name opens for that verb only, so another verb's value under the same name (a session record's launch
// token) never rides on it. Add a field here only with the verb that emits it and what the value holds.
var verbReplyFields = map[string]map[string]string{ //nolint:gochecknoglobals // a reviewed constant table
	"device-ask": {"answered": "bool: a person gave the device back", "waited_s": "number"},
	"device-clipboard": {"change_count": "number", "text_bytes": "number", "has_strings": "bool", "has_urls": "bool",
		"has_images": "bool", "set": "bool: the script set the clipboard"},
	"device-push": {"delivered": "bool", "outcome": "fixed word from the display host", "foreground": "bool",
		"fetch": "fixed word", "fetch_answered": "bool", "fetch_ms": "number"},
	"device-keyboard":      {"change": "the script's own change word", "enabled": "the guest's enabled keyboard ids"},
	"device-accessibility": {"text_size": "one of twelve known names", "contrast": "fixed word: on or off", "reduce_motion": "fixed word: on or off"},
	"device-location": {"change": "the script's own change word", "latitude": "number", "longitude": "number",
		"points": "the script's own waypoints", "metres": "number"},
	"device-privacy": {"change": "the script's own change word", "bundle": "the script's own bundle id",
		"services": "the script's own service names"},
	"device-face-id": {"change": "the script's own change word", "enrolled": "bool", "asking": "bool"},
	"device-background-task": {"tasks": "identifiers that the app registered, with truth values", "task": "an identifier of the app", "kind": "refresh or processing", "success": "true or false",
		"expired": "true or false", "took_ms": "number", "left_out": "number", "hint": "a fixed sentence"},
	"device-haptics": {"felt": "fixed words, with numbers", "count": "number", "began": "true or false", "hint": "a fixed sentence"},
	"device-web": {"pages": "titles, addresses and places of the app's web pages", "page": "number", "type": "a JavaScript type", "value": "what the script gave, from the app's page", "cut": "true when something is missing",
		"count": "number", "lines": "what the page wrote to its console", "began": "true or false", "hint": "a fixed sentence"},
	"device-memory": {"given_back": "number", "bytes": "number", "blocks": "number", "stood_still_ms": "number", "rounds": "number", "lost": "names of the app's own types, properties and functions, with numbers",
		"system_lost": "numbers", "stayed": "names of the app's own types and functions, with numbers", "holders": "names of types, properties and globals, with a fixed sentence", "like": "names of types",
		"own": "names of types with numbers", "largest": "names of iOS's types with numbers", "notes": "sentences of the core with numbers", "hint": "a fixed sentence"},
	"device-profile": {"running": "bool", "rate": "number", "at_most_s": "number", "seconds": "number", "cpu_seconds": "number", "looks": "number", "frostline_seconds": "number",
		"functions": "names of the app's own functions and libraries, with numbers", "stalls": "numbers and names of functions, the app's and iOS's", "threads": "names of threads with a share",
		"system": "names of iOS's libraries with a share", "inside": "names of functions and libraries with a share", "notes": "sentences of the core with numbers", "out": "the script's own output path", "hint": "a fixed sentence"},
	"device-shake": {"shaken": "bool", "route": "guest route string, at most 64 runes"},
	"device-motion": {"change": "the script's own change word", "mode": "fixed word: set or rest", "attitude": "the script's own angles",
		"acceleration": "three finite numbers from the guest", "sensors": "four known sensor names, each three integer counts from the guest"},
	"device-camera": {"change": "the script's own change word", "mode": "fixed word: on or off", "picture": "two positive integers from the guest",
		"code": "bool", "code_drawn": "bool", "app": "five known count names, each a non-negative integer from the guest"},
	"device-conditions": {"conditions": "the preset in force: its name and numbers, the caller's own or the kit's", "since": "a time",
		"seed": "number", "cpu_percent": "number", "outside": "far ends (address and port) of the device's own connections",
		"refused": "host names the device asked for, plain by hostText, ports, and fixed words", "ports": "ports of the relay",
		"carried": "counters of the relay", "ended": "fixed words", "presets": "the kit's presets and the account's own", "saved": "the script's own name",
		"removed": "the script's own name"},
	"device-bluetooth": {"change": "the script's own change word", "answered": "bool",
		"outcome": "one word of a-z and - from the guest (privacyWord)", "radio": "fixed word: on, off or none",
		"app": "nine known count names, each a non-negative integer from the guest"},
	"net-calls": {"calls": "the app's own calls, their secrets hidden by netcalls.Veil", "total": "number", "record": "a fixed sentence with a time",
		"call": "one of them in full, hidden the same way, each body at most 24 KiB", "hidden": "the names of what was hidden", "fakes": "the script's own fakes and a count each",
		"unmet": "sentences of the core, with addresses hidden the same way", "not_seen": "sentences of the core, with addresses hidden the same way", "hint": "a fixed sentence"},
	"net-fake": {"id": "number", "for": "the script's own words", "gives": "fixed words and numbers", "in_force": "a fixed sentence", "note": "a fixed sentence", "hint": "a fixed sentence"},
	"net-clear": {"cleared": "the script's own fakes and a count each", "left": "number",
		"unmet": "sentences of the core, with addresses hidden by netcalls.Veil"},
	"net-record": {"out": "the script's own output path", "format": "fixed format name", "recorded": "number of captured entries",
		"bytes": "cassette byte size", "match": "fixed word: exact or path", "skipped": "number of skipped calls",
		"deduplicated": "number of replaced duplicate entries", "not_seen": "sentences of the core, with addresses hidden by netcalls.Veil",
		"hint": "a fixed sentence"},
	"net-replay": {"loaded": "number of replayed entries", "strict": "bool", "match": "fixed word: exact or path",
		"cleared": "number of cleared prior fakes", "in_force": "a fixed sentence", "hint": "a fixed sentence"},
	"device-pause":      {"paused": "bool", "already": "bool"},
	"device-resume":     {"paused": "bool", "already": "bool"},
	"frame":             {"flags": "sentences of the core; why a frame has no picture may quote at most 80 printable characters of the display host"},
	"device-home":       {"foreground": "bool", "frame_returned": "bool", "for_s": "number"},
	"device-foreground": {"foreground": "bool", "frame_returned": "bool", "for_s": "number"},
	"device-lock":       {"locked": "bool", "already": "bool", "foreground": "bool", "frame_returned": "bool"},
	"device-unlock":     {"locked": "bool", "already": "bool", "foreground": "bool", "frame_returned": "bool"},
	"test-flow":         {"flow_run": "{id, steps, states: [{id, step, labels}]} from the caller's own flow"},
	"test-save": {"steps": "number", "checks": "number", "needs": "names of variables, made by the core", "notes": "sentences of the core with numbers", "app_id": "the app's bundle id",
		"flow": "the script's own calls as a flow, with labels of the screen it read", "out": "the script's own output path", "hint": "a fixed sentence"},
	"test-xctest": {"flow_run": "{id, steps, states: [{id, step, labels}]} from the caller's own flow"},
}

// ProjectVerb is Project for one verb's reply: RESULT_FIELDS and the verb's own reviewed fields (verbReplyFields).
func ProjectVerb(route string, result runjson.Object) runjson.Object {
	own := verbReplyFields[route]
	allowed := func(key string) bool {
		_, reviewed := own[key]
		return reviewed || resultFields()[key]
	}
	if route == "net-calls" || route == "net-fake" || route == "net-clear" { // addresses, headers and bodies are what was asked for: the core hid their secrets
		return projectWith(result, allowed, func(node any) any {
			return cleanWith(node, 6, func(string) bool { return false }, func(v string) string { return firstRunes(v, 32<<10) })
		})
	}
	return project(result, allowed)
}

// Project is a total projection of a verb's reply with no unbounded tool fields, paths or credentials: the fields a script may
// read (RESULT_FIELDS), six levels deep, cut as clean cuts them; one larger than 64 KiB keeps its verdict and says truncated.
func Project(result runjson.Object) runjson.Object {
	return project(result, func(key string) bool { return resultFields()[key] })
}

func project(result runjson.Object, allowed func(string) bool) runjson.Object {
	return projectWith(result, allowed, func(node any) any { return clean(node, 6) })
}

func projectWith(result runjson.Object, allowed func(string) bool, clean func(any) any) runjson.Object {
	kept := runjson.Object{}
	for key, value := range result {
		if allowed(key) {
			kept[key] = value
		}
	}
	projected, _ := clean(kept).(runjson.Object)
	if pythonSize(projected) <= projectMax {
		return projected
	}
	out := runjson.Object{"truncated": true}
	for _, key := range []string{"ok", "error", "message", "state", "count"} {
		if v, ok := projected[key]; ok {
			out[key] = v
		}
	}
	return out
}
