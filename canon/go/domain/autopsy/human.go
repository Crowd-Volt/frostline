package autopsy

import (
	"fmt"
	"strings"

	"frostline/domain/observe"
)

// LastPicture is the picture the supervisor leaves in the run of an app that ended at its start (frostline_core._keep_last_picture).
const LastPicture = "last-picture.png"

// callersPath is a path of the account's device namespace as the account's own shell finds it: the state folder has another name there.
func callersPath(path string) string {
	if rest, ok := strings.CutPrefix(path, "/var/lib/frostline/"); ok {
		return "~/.local/state/frostline/" + rest
	}
	return path
}

// RenderHuman is render_human: the readable lines of an answer.
func RenderHuman(o *Obj) []string {
	v, h, an, ui, run := o.Obj("verdict"), o.Obj("hints"), o.Obj("anomalies"), o.Obj("ui_state"), o.Obj("run")
	if v == nil {
		v = NewObj()
	}
	if h == nil {
		h = NewObj()
	}
	if an == nil {
		an = NewObj()
	}
	if ui == nil {
		ui = NewObj()
	}
	if run == nil {
		run = NewObj()
	}
	kind := "unknown"
	if v.Has("kind") {
		kind = pyStr(v.Get("kind"))
	}
	layer := "unknown"
	if h.Has("suspected_layer") {
		layer = pyStr(h.Get("suspected_layer"))
	}
	lines := []string{fmt.Sprintf("Autopsy %s [%s / %s]: %s", pyStr(firstTruthy(run.Get("name"), "?")), kind, layer, pyStr(firstTruthy(v.Get("summary"), "")))}
	if truthy(v.Get("signal")) || v.Get("exit_code") != nil {
		sig := asObj(v.Get("signal"))
		exit := "-"
		if v.Get("exit_code") != nil {
			exit = pyStr(v.Get("exit_code"))
		}
		lines = append(lines, fmt.Sprintf("  Death     signal=%s exit_code=%s process=%s", pyStr(firstTruthy(sig.Get("name"), "-")), exit,
			programName(pyStr(firstTruthy(asObj(v.Get("faulting_process")).Get("name"), "-")))))
	}
	frames := v.List("stack_frames")
	for _, f := range first(frames, 6) {
		fr := asObj(f)
		var loc value
		switch {
		case truthy(fr.Get("symbol")):
			loc = placeName(pyStr(fr.Get("symbol")))
		case truthy(fr.Get("image")) && truthy(fr.Get("offset")):
			loc = programName(pyStr(fr.Get("image"))) + "+" + pyStr(fr.Get("offset"))
		default:
			loc = firstTruthy(fr.Get("address"), "?")
		}
		index := value(int64(0))
		if fr.Has("index") {
			index = fr.Get("index")
		}
		lines = append(lines, fmt.Sprintf("  #%s        %s (%s)", pyStr(index), pyStr(loc), pyStr(firstTruthy(fr.Get("symbolized_by"), "raw"))))
	}
	var counts []string
	if c, ok := an.Get("counts_by_kind").(*Obj); ok {
		for _, k := range c.Keys() {
			if truthy(c.Get(k)) {
				counts = append(counts, fmt.Sprintf("%s=%s", k, pyStr(c.Get(k))))
			}
		}
	}
	summary := strings.Join(counts, ", ")
	if summary == "" {
		summary = "none"
	}
	lines = append(lines, fmt.Sprintf("  Anomalies %s total (%s shown): %s", pyStr(numOr0(an.Get("total_seen"))), pyStr(numOr0(an.Get("returned"))), summary))
	if truthy(ui.Get("available")) || truthy(ui.Get("frames")) {
		foc := asObj(ui.Get("focused_element"))
		focus := firstTruthy(foc.Get("label"), foc.Get("id"), "none")
		lines = append(lines, fmt.Sprintf("  UI        nodes=%s alerts=%d focused=%s frames=%d", pyStr(numOr0(ui.Get("node_count"))),
			len(ui.List("visible_alerts")), programName(pyStr(focus)), len(ui.List("frames"))))
	}
	for _, f := range ui.List("frames") {
		if path := asObj(f).Str("path"); path == LastPicture {
			lines = append(lines, "  Picture   "+callersPath(pyStr(run.Get("path")))+"/"+path+"   (the screen as the app left it)")
		}
	}
	if truthy(h.Get("rationale")) {
		lines = append(lines, fmt.Sprintf("  Suspect   %s (%s): %s", pyStr(h.Get("suspected_layer")), pyStr(h.Get("confidence")), pyStr(h.Get("rationale"))))
	}
	acts := h.List("next_actions")
	for _, a := range first(acts, 2) {
		act := asObj(a)
		var cites []string
		for _, c := range act.List("evidence") {
			cites = append(cites, citedLine(pyStr(c)))
		}
		suffix := ""
		if len(cites) > 0 {
			suffix = " [" + strings.Join(cites, ", ") + "]"
		}
		lines = append(lines, fmt.Sprintf("  Next      %s%s", pyStr(act.Get("action")), suffix))
	}
	if truthy(o.Get("next")) {
		lines = append(lines, "  Command   "+pyStr(o.Get("next")))
	}
	for i, line := range lines { // the summary, the frames and the reasons are the guest's bytes: no escape reaches a terminal
		lines[i] = observe.TerminalText(line)
	}
	return lines
}

func numOr0(v value) value {
	if v == nil {
		return int64(0)
	}
	return v
}
