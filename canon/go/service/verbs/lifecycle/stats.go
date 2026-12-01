package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"

	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// statsDefaultSeconds is `stats`' window when none is named (frostline_commands/interactive_specs.StatsArgs).
const statsDefaultSeconds = 5.0

// Stats serves `frostline stats` (frostline_commands/observation.stats): one measured window of the app's frame rate, what the
// screen showed and the memory and CPU of every process of the device. The device runtime measures it (`_runtime state`:
// it reads the guest's present record and the app's log); the verb checks the window, answers and renders.
type Stats struct{ Reads }

// Handle answers one stats call.
func (h *Stats) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	seconds := statsDefaultSeconds
	if args, ok := typedArgs[schema.StatsArgs](c.Args); ok && args.Seconds != nil {
		seconds = *args.Seconds
	}
	if !(seconds >= 0.2 && seconds <= 600) { // a NaN is refused too
		return h.refuseLaunch(c, "stats", started, cliFail("usage", "--seconds takes 0.2 to 600 (wall seconds)", nil)), nil
	}
	if h.State == nil {
		return h.stepFailure(c, "stats", started, errors.New("no runtime state"))
	}
	obj, err := h.State.Stats(ctx, h.asker(c), seconds)
	if err != nil {
		return h.stepFailure(c, "stats", started, err)
	}
	res, err := stepAnswerOf(obj)
	if err != nil {
		return h.stepFailure(c, "stats", started, err)
	}
	scale := 1
	if n, ok := res["time_scale"].(float64); ok && n >= 1 {
		scale = int(n)
	}
	return h.scaled(c, "stats", started, res, scale, func(status.Marks) []string { return statsLines(res) })
}

// Native is stats, ready to register: a repeat measures another window.
func (h *Stats) Native() service.Native {
	return service.Native{Name: "stats", Handle: h.Handle, Repeat: service.ReadOnly, Gate: service.GrantRequired, OnLiveDevice: true}
}

// pyG formats as Python's %g does (six significant digits, no trailing zeros, e or plain by exponent).
func pyG(v float64) string {
	if v == 0 || math.IsNaN(v) || math.IsInf(v, 0) {
		return fmt.Sprint(v)
	}
	exp := int(math.Floor(math.Log10(math.Abs(v))))
	if exp < -4 || exp >= 6 {
		s := strconv.FormatFloat(v, 'e', 5, 64)
		mant, e, _ := strings.Cut(s, "e")
		if strings.Contains(mant, ".") {
			mant = strings.TrimRight(strings.TrimRight(mant, "0"), ".")
		}
		sign, digits := e[:1], strings.TrimLeft(e[1:], "0")
		if len(digits) < 2 {
			digits = strings.Repeat("0", 2-len(digits)) + digits
		}
		return mant + "e" + sign + digits
	}
	s := strconv.FormatFloat(v, 'f', max(0, 5-exp), 64)
	if strings.Contains(s, ".") {
		s = strings.TrimRight(strings.TrimRight(s, "0"), ".")
	}
	return s
}

// pyS is str() of a JSON value as Python prints it in a "%s": None for null, True and False, numbers as repr.
func pyS(v any) string {
	switch x := v.(type) {
	case nil:
		return "None"
	case bool:
		if x {
			return "True"
		}
		return "False"
	case json.Number:
		return x.String()
	case float64:
		if x == math.Trunc(x) && math.Abs(x) < 1e16 {
			return strconv.FormatFloat(x, 'f', 1, 64)
		}
		return strconv.FormatFloat(x, 'g', -1, 64)
	case string:
		return x
	}
	return fmt.Sprint(v)
}

func num(m map[string]any, k string) float64 {
	f, _ := m[k].(float64)
	return f
}

func obj(m map[string]any, k string) map[string]any {
	o, _ := m[k].(map[string]any)
	return o
}

func strField(m map[string]any, k string) string {
	s, _ := m[k].(string)
	return s
}

// statsLines is frostline_stats.render: readable lines for a terminal.
func statsLines(o map[string]any) []string {
	af, d := obj(o, "app_fps"), obj(o, "display")
	head := pyG(num(o, "seconds")) + " s window"
	if ts := num(o, "time_scale"); ts != 0 && ts != 1 {
		head += fmt.Sprintf(", time scale %d (rates per wall second)", int(ts))
	}
	lines := []string{head}
	if af["fps"] != nil {
		lines = append(lines, fmt.Sprintf("app frames     %.1f a second  (Metal layer, %d frames; interval p50 %.1f ms, worst p90 %.1f ms)",
			num(af, "fps"), int(num(af, "frames")), num(af, "interval_ms_p50"), num(af, "interval_ms_p90_worst")))
	} else {
		lines = append(lines, "app frames     not measured: "+strField(af, "why"), "               "+strField(af, "how"))
	}
	lines = append(lines, fmt.Sprintf("screen         %s changed frames a second shown, %s rendered by the compositor  (not the app's frame rate)",
		pyS(d["screen_changes_per_s"]), pyS(d["compositor_frames_per_s"])))
	if a := obj(o, "app"); a != nil {
		lines = append(lines, fmt.Sprintf("app process    %s  cpu %.1f %%, main thread %s %%, memory %.1f MB",
			strField(a, "name"), num(a, "cpu_pct"), pyS(a["main_thread_cpu_pct"]), num(a, "rss_mb")))
		threads, _ := a["busiest_threads"].([]any)
		for _, t := range threads[:min(len(threads), 3)] {
			tm, _ := t.(map[string]any)
			name := []rune(observe.TerminalText(strField(tm, "name")))
			lines = append(lines, fmt.Sprintf("                 thread %-24s %5.1f %%", string(name[:min(len(name), 24)]), num(tm, "cpu_pct")))
		}
	}
	procs, _ := o["processes"].([]any)
	lines = append(lines, fmt.Sprintf("device         %d processes, %.1f MB, cpu %.1f %%", len(procs), num(o, "total_rss_mb"), num(o, "total_cpu_pct")))
	for _, p := range procs[:min(len(procs), 8)] {
		pm, _ := p.(map[string]any)
		name := []rune(observe.TerminalText(strField(pm, "name")))
		lines = append(lines, fmt.Sprintf("  %-28s %8.1f MB (peak %.1f, %+.1f)  cpu %5.1f %%",
			string(name[:min(len(name), 28)]), num(pm, "rss_mb"), num(pm, "rss_peak_mb"), num(pm, "rss_change_mb"), num(pm, "cpu_pct")))
	}
	if len(procs) > 8 {
		lines = append(lines, fmt.Sprintf("  ... %d more (--json for all)", len(procs)-8))
	}
	return lines
}
