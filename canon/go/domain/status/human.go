package status

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"strconv"
	"strings"
	"unicode"
)

// Marks are the human status marks: Unicode, or ASCII when the caller's error stream is not UTF-8 (frostline_ui.UI.mark).
type Marks struct{ OK, Warn, Dot string }

// UnicodeMarks and ASCIIMarks are frostline_ui.UI.mark's two sets.
var (
	UnicodeMarks = Marks{OK: "✓", Warn: "!", Dot: "·"}
	ASCIIMarks   = Marks{OK: "+", Warn: "!", Dot: "-"}
)

// object is a decoded status answer: the renderer reads it as frostline_human does, key by key.
type object map[string]json.RawMessage

func (o object) has(k string) bool { return present(o[k]) }

func (o object) truthy(k string) bool { return truthy(o[k]) }

func (o object) str(k string) string { return pyText(o[k]) }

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

// Sentence is frostline_human._sentence: a capital first letter and a closing full stop.
func Sentence(m string) string {
	m = strings.TrimFunc(m, pySpace)
	if m == "" {
		m = "Something went wrong"
	}
	r := []rune(m)
	r[0] = unicode.ToUpper(r[0])
	m = string(r)
	if strings.HasSuffix(m, ".") || strings.HasSuffix(m, "?") || strings.HasSuffix(m, "!") || strings.HasSuffix(m, ")") {
		return m
	}
	return m + "."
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
	reason := pyText(ev["exit_signal"])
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
	lines := []string{"  App exit observed " + pyText(ev["observed_at"]) + detail}
	var tail []json.RawMessage
	if json.Unmarshal(ev["log_tail"], &tail) == nil {
		for _, l := range tail {
			lines = append(lines, "  "+pyText(l))
		}
	}
	return lines
}

func statusLines(m Marks, o object) []string {
	st := o.str("state")
	if !o.has("state") || st == "none" || !o.truthy("session") {
		return []string{"No app is running.  Start one: frostline up NAME   (frostline apps lists them)"}
	}
	session := o.str("session")
	if st == "ready" {
		dtPart := ""
		if dt := o.sub("device_type"); dt.truthy("name") && dt.truthy("points") {
			var pts []float64
			if json.Unmarshal(dt["points"], &pts) == nil && len(pts) >= 2 {
				dtPart = fmt.Sprintf(", %s %dx%d", dt.str("name"), int64(pts[0]), int64(pts[1]))
			}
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
		return []string{m.OK + " Running  (session " + session + dtPart + ", up " + HumanTime(up) + left + lean + ")"}
	}
	if o.truthy("app_gone") || o.truthy("server_died") {
		what := o.str("server_died")
		if o.truthy("app_gone") {
			what = o.str("app_gone")
		}
		lines := []string{m.Warn + " The app is gone: " + what + "  (session " + session + ")"}
		lines = append(lines, appExitLines(o.sub("app_exit"))...)
		return append(lines, "  Next  "+o.str("next"))
	}
	if st == "ended" || st == "failed" {
		reason := ""
		if o.truthy("reason") {
			reason = ": " + o.str("reason")
		}
		return []string{"No app is running.  Last session " + session + " " + st + reason + "."}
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
	budget := o.sub("frame_budget")
	if budget.truthy("active") || budget.truthy("throttled_ms") {
		ms, _ := budget.num("throttled_ms")
		if budget.truthy("active") {
			lines = append(lines, fmt.Sprintf("%s Frame sampling throttled (%.2f s total)", m.Warn, ms/1000))
		} else {
			lines = append(lines, fmt.Sprintf("  Frame sampling was throttled for %.2f s", ms/1000))
		}
	}
	if cache := o.sub("shared_cache"); cache.str("background") == "failed" && !cache.truthy("ready") {
		lines = append(lines, "  "+cache.str("note"), "  Next  "+cache.str("next"))
	}
	var schemes []json.RawMessage
	if o.truthy("url_schemes") && json.Unmarshal(o["url_schemes"], &schemes) == nil {
		parts := make([]string, 0, len(schemes))
		for _, s := range schemes {
			parts = append(parts, pyText(s))
		}
		lines = append(lines, "  URL schemes  "+strings.Join(parts, ", "))
		var routes []json.RawMessage
		if json.Unmarshal(o["fixture_routes"], &routes) == nil {
			for _, r := range routes {
				lines = append(lines, "  Fixture  "+pyText(r))
			}
		}
	}
	if effect := o.sub("effect"); effect.truthy("screen_may_be_stale") {
		lines = append(lines, "  "+effect.str("note"), "  Check  "+effect.str("check"))
	}
	return lines
}
