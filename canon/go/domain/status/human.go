package status

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// Marks are the human status marks: Unicode, or ASCII when the caller's error stream is not UTF-8 (frostline_ui.UI.mark).
type Marks struct{ OK, Fail, Warn, Dot string }

// UnicodeMarks and ASCIIMarks are frostline_ui.UI.mark's two sets.
var (
	UnicodeMarks = Marks{OK: "✓", Fail: "✗", Warn: "!", Dot: "·"}
	ASCIIMarks   = Marks{OK: "+", Fail: "x", Warn: "!", Dot: "-"}
)

// MarksFor is the set Python's CLI prints with for a caller's locale (the first of LC_ALL, LC_CTYPE and LANG that is
// set): its error stream is UTF-8 for no locale, C or POSIX (Python coerces them to C.UTF-8) and for a UTF-8 codeset;
// any other locale gives ASCII marks when it is installed (installed says so), and falls back to C, so UTF-8, when it
// is not.
func MarksFor(locale string, installed func(string) bool) Marks {
	name, _, _ := strings.Cut(locale, "@")
	if name == "" || name == "C" || name == "POSIX" {
		return UnicodeMarks
	}
	if _, codeset, ok := strings.Cut(name, "."); ok && NormalizeCodeset(codeset) == "utf8" {
		return UnicodeMarks
	}
	if installed != nil && installed(locale) {
		return ASCIIMarks
	}
	return UnicodeMarks
}

// NormalizeCodeset is glibc's _nl_normalize_codeset: letters lowered, digits kept, the rest dropped, and "iso" before a
// codeset of digits only.
func NormalizeCodeset(codeset string) string {
	var b strings.Builder
	digits := true
	for _, r := range codeset {
		switch {
		case r >= 'A' && r <= 'Z':
			b.WriteRune(r + 'a' - 'A')
			digits = false
		case r >= 'a' && r <= 'z':
			b.WriteRune(r)
			digits = false
		case r >= '0' && r <= '9':
			b.WriteRune(r)
		}
	}
	if digits && b.Len() > 0 {
		return "iso" + b.String()
	}
	return b.String()
}

// object is a decoded status answer: the renderer reads it as frostline_human does, key by key.
type object map[string]json.RawMessage

func (o object) has(k string) bool { return present(o[k]) }

func (o object) truthy(k string) bool { return truthy(o[k]) }

// str is a field as Python's str() prints it, with its terminal controls and escape sequences removed: guest text (a
// launch's last log lines in reason, a plist's URL schemes) never reaches the caller's terminal raw, and a line break
// in a value cannot start a line of its own (REVIEW-1596 S1).
func (o object) str(k string) string { return text(o[k]) }

// text is pyText without terminal controls.
func text(raw json.RawMessage) string { return observe.TerminalText(pyText(raw)) }

func (o object) sub(k string) object {
	var m object
	if json.Unmarshal(o[k], &m) != nil {
		return object{}
	}
	return m
}

func (o object) num(k string) (float64, bool) {
	var f float64
	if json.Unmarshal(o[k], &f) != nil || !present(o[k]) {
		return 0, false
	}
	return f, true
}

// pyText is Python's str() of a JSON value: strings as they are, None, True/False, ints, floats with a fraction part.
func pyText(raw json.RawMessage) string {
	t := bytes.TrimSpace(raw)
	if len(t) == 0 || string(t) == "null" {
		return "None"
	}
	switch t[0] {
	case '"':
		var s string
		if json.Unmarshal(t, &s) == nil {
			return s
		}
	case 't':
		return "True"
	case 'f':
		return "False"
	}
	if f, err := strconv.ParseFloat(string(t), 64); err == nil {
		if bytes.ContainsAny(t, ".eE") {
			return pyFloat(f)
		}
		return string(t)
	}
	return string(t) // a list or an object: not a field status renders
}

// pyFloat is Python's repr of a float.
func pyFloat(f float64) string {
	switch {
	case math.IsInf(f, 1):
		return "inf"
	case math.IsInf(f, -1):
		return "-inf"
	case math.IsNaN(f):
		return "nan"
	}
	s := strconv.FormatFloat(f, 'g', -1, 64)
	if e := strings.IndexByte(s, 'e'); e >= 0 {
		exp, _ := strconv.Atoi(s[e+1:])
		if exp < -4 || exp >= 16 { // Python's repr keeps an exponent here, with at least two digits
			digits := s[e+2:]
			if len(digits) < 2 {
				digits = "0" + digits
			}
			return s[:e] + "e" + s[e+1:e+2] + digits
		}
		s = strconv.FormatFloat(f, 'f', -1, 64)
	}
	if !strings.ContainsAny(s, ".e") {
		s += ".0"
	}
	return s
}

// HumanTime is frostline_ui.human_time.
func HumanTime(seconds float64) string {
	s := int64(math.Max(0, Round(seconds, 0)))
	if s < 60 {
		return fmt.Sprintf("%d s", s)
	}
	m, s := s/60, s%60
	if m < 60 {
		return fmt.Sprintf("%dm %02ds", m, s)
	}
	return fmt.Sprintf("%dh %02dm", m/60, m%60)
}

// HumanBytes is frostline_ui.human_bytes.
func HumanBytes(n float64) string {
	for _, unit := range []string{"B", "KB", "MB", "GB", "TB"} {
		if n < 1000 && n > -1000 || unit == "TB" {
			switch {
			case unit == "B" || unit == "KB":
				return fmt.Sprintf("%d %s", int64(n), unit)
			case n < 100:
				return fmt.Sprintf("%.1f %s", n, unit)
			}
			return fmt.Sprintf("%.0f %s", n, unit)
		}
		n /= 1000
	}
	return ""
}

// Sentence is frostline_human._sentence: a capital first letter and a closing full stop.
func Sentence(m string) string {
	m = strings.TrimFunc(observe.TerminalText(m), pySpace)
	if m == "" {
		m = "Something went wrong"
	}
	m = pyUpper(m)
	if strings.HasSuffix(m, ".") || strings.HasSuffix(m, "?") || strings.HasSuffix(m, "!") || strings.HasSuffix(m, ")") {
		return m
	}
	return m + "."
}

// pyUpper is m with its first character as Python's str.upper gives it (a few become two or three: ß is SS).
// iOS, iPhone and iPad begin a sentence as they are.
func pyUpper(m string) string {
	r, size := utf8.DecodeRuneInString(m)
	if next, _ := utf8.DecodeRuneInString(m[size:]); unicode.IsUpper(next) {
		return m
	}
	if u, ok := fullUpper[r]; ok {
		return u + m[size:]
	}
	return string(unicode.ToUpper(r)) + m[size:]
}

func pySpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }

func capitalize(s string) string {
	r := []rune(strings.ToLower(s))
	if len(r) > 0 {
		r[0] = unicode.ToUpper(r[0])
	}
	return string(r)
}

func appExitLines(ev object) []string {
	if len(ev) == 0 {
		return nil
	}
	reason := text(ev["exit_signal"])
	hasReason := truthy(ev["exit_signal"])
	if _, ok := ev["exit_status"]; ok {
		var n int64
		_ = json.Unmarshal(ev["exit_status"], &n)
		reason, hasReason = fmt.Sprintf("exit status %d", n), true
	}
	detail := ""
	if hasReason {
		detail = " (" + reason + ")"
	}
	lines := []string{"  App exit observed " + text(ev["observed_at"]) + detail}
	var tail []json.RawMessage
	if json.Unmarshal(ev["log_tail"], &tail) == nil {
		for _, l := range tail {
			lines = append(lines, "  "+text(l))
		}
	}
	return lines
}

// wayLines are the next step an object holds: the command, the other commands and the words for a person, each on its line.
func wayLines(o object) []string {
	var lines []string
	if o.truthy("next") {
		lines = append(lines, "  Next  "+o.str("next"))
	}
	var or []string
	if json.Unmarshal(o["or"], &or) == nil {
		for _, other := range or {
			lines = append(lines, "  Or    "+other)
		}
	}
	if o.truthy("hint") {
		lines = append(lines, "  Hint  "+o.str("hint"))
	}
	return lines
}

func statusLines(m Marks, o object) []string {
	st := o.str("state")
	session, last := o.str("session"), o.sub("last")
	if !o.truthy("session") && last.truthy("session") {
		session = last.str("session")
	} else if !o.has("state") || st == "none" || !o.truthy("session") {
		return []string{"No app is running.", "  Next  " + nextstep.Frostline("app", "list").Said("").Next, "  Hint  up starts one of these names"}
	}
	if st == "ready" {
		dtPart := ""
		if dt := o.sub("device_type"); dt.truthy("name") && dt.truthy("points") {
			var pts []float64
			if json.Unmarshal(dt["points"], &pts) == nil && len(pts) >= 2 {
				dtPart = fmt.Sprintf(", %s %dx%d", dt.str("name"), int64(pts[0]), int64(pts[1]))
			}
		}
		if runs := lifecycle.RuntimeWords(o.str("variant")); len(runs) == 2 { // another iOS than the default one
			dtPart += ", iOS " + runs[1]
		}
		up, _ := o.num("uptime_s")
		left := ""
		if rem, ok := o.num("remaining_s"); ok && rem != 0 {
			left = ", " + HumanTime(rem) + " left"
		}
		lean := ""
		if o.str("profile") == "lean" {
			lean = ", lean profile"
		}
		if o.truthy("navigation") {
			lean += ", instant navigation"
		}
		return []string{m.OK + " Running  (session " + session + dtPart + ", up " + HumanTime(up) + left + lean + ")"}
	}
	if st == "stalled" {
		return append([]string{m.Warn + " Stalled: " + o.str("reason") + "  (session " + session + ")"}, wayLines(o)...)
	}
	if o.truthy("app_gone") || o.truthy("server_died") {
		what := o.str("server_died")
		if o.truthy("app_gone") {
			what = o.str("app_gone")
		}
		lines := []string{m.Warn + " The app is gone: " + what + "  (session " + session + ")"}
		lines = append(lines, appExitLines(o.sub("app_exit"))...)
		return append(lines, wayLines(o)...)
	}
	if st == "ended" || st == "failed" {
		reason := ""
		if o.truthy("reason") {
			reason = ": " + o.str("reason")
		}
		lines := []string{"No app is running.  Last session " + session + " " + st + reason + "."}
		return append(lines, wayLines(o)...)
	}
	return []string{m.Dot + " " + capitalize(st) + "  (session " + session + ")"}
}

// HumanLines is frostline_human.render for a status answer, as the CLI prints it through the core today: no colour
// (its error stream is not a terminal there), the marks of the caller's encoding.
func HumanLines(m Marks, answer []byte) []string {
	var o object
	if json.Unmarshal(answer, &o) != nil {
		return nil
	}
	lines := statusLines(m, o)
	if o.truthy("label") {
		device := "solo"
		if o.truthy("device") {
			device = o.str("device")
		}
		lines = append(lines, "  Device  "+device+" ("+o.str("label")+")")
	}
	if paused := o.sub("paused"); paused.truthy("next") { // device pause stopped its processes (the background build's own pause has no next)
		lines = append(append(lines, "  Paused  "+paused.str("why")), wayLines(paused)...)
	}
	if asleep := o.sub("asleep"); asleep.truthy("why") {
		lines = append(lines, "  Asleep  "+asleep.str("why"))
	}
	if o.truthy("sleep_idle_unread") {
		lines = append(lines, "  Sleep   "+o.str("sleep_idle_unread"))
	}
	budget := o.sub("frame_budget")
	if budget.truthy("active") || budget.truthy("throttled_ms") {
		ms, _ := budget.num("throttled_ms")
		if budget.truthy("active") {
			lines = append(lines, fmt.Sprintf("%s Frame sampling throttled (%.2f s total)", m.Warn, ms/1000))
		} else {
			lines = append(lines, fmt.Sprintf("  Frame sampling was throttled for %.2f s", ms/1000))
		}
	}
	if cache := o.sub("shared_cache"); (cache.str("background") == "failed" || cache.truthy("refused")) && !cache.truthy("ready") {
		lines = append(append(lines, "  "+cache.str("note")), wayLines(cache)...)
	}
	if views := o.sub("stored_views"); views.truthy("note") { // one that did not pass its check: nothing to do at once, and it takes room
		lines = append(append(lines, "  "+views.str("note")), wayLines(views)...)
	}
	var schemes []json.RawMessage
	if o.truthy("url_schemes") && json.Unmarshal(o["url_schemes"], &schemes) == nil {
		parts := make([]string, 0, len(schemes))
		for _, s := range schemes {
			parts = append(parts, text(s))
		}
		lines = append(lines, "  URL schemes  "+strings.Join(parts, ", "))
		var routes []json.RawMessage
		if json.Unmarshal(o["fixture_routes"], &routes) == nil {
			for _, r := range routes {
				lines = append(lines, "  Fixture  "+text(r))
			}
		}
	}
	if effect := o.sub("effect"); effect.truthy("screen_may_be_stale") {
		lines = append(lines, "  "+effect.str("note"), "  Check  "+effect.str("check"))
	}
	return lines
}
