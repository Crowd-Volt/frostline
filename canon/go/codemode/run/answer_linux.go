//go:build linux

package run

import (
	"bytes"
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"

	"frostline/codemode/runjson"
	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// The order in which a run's answer is read: one line that says how it went, the app's own JavaScript error when it had one, whether that is
// well, which call failed and where its picture lies, what to do next; then what the script printed and the screen. What only a program asks for comes last, and a field that
// stands in neither list between the two, by letter.
var (
	answerFirst = []string{"message", "js_error", "ok", "error", "failed_call", "line", "image_paths", "image_attached", "image_reason", "image_error", //nolint:gochecknoglobals // a constant list
		"hint", "next", "or", "fakes_unmet", "accepted", "did_you_mean", "argument", "unsure_js_error", "stdout", "first_unmet", "screen", "rows"}
	answerLast = []string{"calls", "trace", "trace_omitted", "image_reasons", "wall_ms", "typecheck", "typecheck_reason", "run_id", "cmd", "kind", "source", "truncated"} //nolint:gochecknoglobals // a constant list
	callFirst  = []string{"step", "line", "verb", "target", "ok", "ms"}                                                                                                   //nolint:gochecknoglobals // a constant list
)

// EncodeAnswer is a run's answer as one line of JSON, in the order it is read.
func EncodeAnswer(out runjson.Object) []byte {
	return inOrder(out, answerFirst, answerLast, func(key string, value any) []byte {
		switch rows, isList := value.([]any); {
		case key == "failed_call":
			return encodeCall(value)
		case key == "js_error" || key == "unsure_js_error":
			if said, isObject := value.(map[string]any); isObject {
				return inOrder(said, jsErrorFirst, nil, func(_ string, value any) []byte { return runjson.Encode(value) })
			}
		case key == "trace" && isList:
			calls := make([][]byte, len(rows))
			for i := range rows {
				calls[i] = encodeCall(rows[i])
			}
			return slices.Concat([]byte("["), bytes.Join(calls, []byte(",")), []byte("]"))
		}
		return runjson.Encode(value)
	})
}

func encodeCall(value any) []byte {
	call, isObject := value.(map[string]any)
	if !isObject {
		return runjson.Encode(value)
	}
	return inOrder(call, callFirst, nil, func(_ string, value any) []byte { return runjson.Encode(value) })
}

// inOrder is object as JSON with the fields of first before all others and those of last after them, the others by letter.
func inOrder(object map[string]any, first, last []string, encode func(key string, value any) []byte) []byte {
	present := func(names []string) []string {
		return slices.DeleteFunc(slices.Clone(names), func(key string) bool { return !has(object, key) })
	}
	between := slices.DeleteFunc(slices.Sorted(maps.Keys(object)), func(key string) bool {
		return slices.Contains(first, key) || slices.Contains(last, key)
	})
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range slices.Concat(present(first), between, present(last)) {
		if i > 0 {
			out.WriteByte(',')
		}
		out.Write(runjson.Encode(key))
		out.WriteByte(':')
		out.Write(encode(key, object[key]))
	}
	out.WriteByte('}')
	return out.Bytes()
}

// diedOf begins the last thing that the worker prints of a script that threw: the error with its stack.
const diedOf = "Possibly unhandled promise rejection: "

// lastWords parts what the worker printed into the script's own output and the error it died of, "" for none. The script may print
// anything, so only the last one counts, and only of a run that did not end well.
func lastWords(printed string) (own, died string) {
	at := strings.LastIndex(printed, diedOf)
	if at < 0 || at > 0 && printed[at-1] != '\n' {
		return printed, ""
	}
	return printed[:at], printed[at+len(diedOf):]
}

var (
	stackFrame = lazyre.New(`^\s+at .*(?:<run>:(\d+)(?::\d+)?\)?|\(native\))$`) // forEach and map are frames of the worker's own, between two of the script's
	messageAt  = lazyre.New(` at <run>:(\d+)(?::\d+)?$`)
)

// eachCallback begins the script that fl.each makes of a callback, and eachCallLines are the lines it puts behind the callback
// (cli/each.Script): none of them is a line that anybody wrote.
const (
	eachCallback  = "const __flEach = ("
	eachCallLines = 2
)

// thrown is what a script died of, in its own words and without the stack: an error of any name and of any number of lines, or a value
// that is no error.
func thrown(died string) string {
	lines := strings.Split(strings.TrimRight(died, "\n "), "\n")
	for len(lines) != 0 && stackFrame.MatchString(lines[len(lines)-1]) {
		lines = lines[:len(lines)-1]
	}
	return clipRunes(strings.TrimSpace(strings.Join(lines, "\n")), failureRunes)
}

// scriptLines are the lines of script that the error's stack names, the innermost first. The stack is the end of what was printed, so a
// message that reads like one is not taken for it.
func scriptLines(died, script string) []int {
	var lines []int
	printed := strings.Split(strings.TrimRight(died, "\n "), "\n")
	most := strings.Count(script, "\n") + 1 // what lies after it is the wrapper (codemode.GuestBody)
	if strings.HasPrefix(script, eachCallback) {
		most -= eachCallLines
	}
	for _, text := range slices.Backward(printed) {
		found := stackFrame.FindStringSubmatch(text)
		if found == nil {
			break
		}
		if line, err := strconv.Atoi(found[1]); err == nil && line >= 1 && line <= most {
			lines = append(lines, line)
		}
	}
	slices.Reverse(lines)
	return slices.Compact(lines) // a callback on one line is two frames
}

// place is " (line 3)", with the lines that called it when a function of the script made the call.
func place(lines []int) string {
	if len(lines) == 0 {
		return ""
	}
	return " (line " + strconv.Itoa(lines[0]) + calledFrom(lines) + ")"
}

func calledFrom(lines []int) string {
	said := ""
	for _, caller := range lines[1:] {
		said += ", called from line " + strconv.Itoa(caller)
	}
	return said
}

// did are the words for a call that did its work and was followed by something else than expected.
func did(verb, target string) string {
	quoted := " " + observe.PyRepr(target)
	switch {
	case verb == "expect" || verb == "wait": // a wait that an alert ended says so itself
		return ""
	case verb == "tap" && target != "":
		return "tapped" + quoted + ", "
	case verb == "type" && target != "" && target != "<focused>":
		return "typed into" + quoted + ", "
	case verb == "type":
		return "typed, "
	case verb == "swipe":
		return "swiped, "
	case verb == "key" && target != "":
		return "pressed" + quoted + ", "
	case verb == "relaunch":
		return "started the app again, "
	case verb == "up":
		return "started the app, "
	}
	return "after d." + scriptPath(verb) + ", "
}

// failedStep is the first line of an answer whose run ended with a failed call: which call, where in the script, and what it says.
func failedStep(call map[string]any, kind, message string, step int64, lines []int) string {
	verb, target := runjson.Text(call["verb"]), runjson.Text(call["target"])
	head := "Step " + strconv.FormatInt(step, 10) + place(lines) + " failed: "
	switch {
	case kind == "expectation":
		return head + did(verb, target) + message
	case strings.HasPrefix(message, "d."+scriptPath(verb)):
		return head + message
	case strings.HasPrefix(message, verb+" "):
		return head + "d." + scriptPath(verb) + message[len(verb):]
	}
	return head + "d." + scriptPath(verb) + ": " + message
}

// maxScreenLabels is how many labels of the screen a failed answer has, and screenLabelRunes how long one of them is.
const (
	maxScreenLabels  = 40
	screenLabelRunes = 80
)

// screenOf is the screen of a failed answer: the words of its rows, each once, as an expectation's own screen has them; a field or a switch
// says its value too. Where there are more than fit, labels_total counts them, as in d.look: what is not in the list may be on the screen.
func screenOf(rows []any) map[string]any {
	labels := screenLabels(rows)
	screen := map[string]any{"labels": labels[:min(len(labels), maxScreenLabels)]}
	if len(labels) > maxScreenLabels {
		screen["labels_total"] = len(labels)
	}
	return screen
}

func screenLabels(rows []any) []any {
	labels := []any{}
	for _, raw := range rows {
		row, _ := raw.(map[string]any)
		label, value := runjson.Text(row["label"]), runjson.Text(row["value"])
		if label == "" {
			label = runjson.Text(row["desc"])
		}
		if on, isSwitch := row["checked"].(bool); isSwitch {
			value = map[bool]string{true: "on", false: "off"}[on]
		}
		if value != "" && !strings.Contains(value, label) && !strings.Contains(label, value) {
			label += " = " + value
		}
		if label = clipRunes(label, screenLabelRunes); label != "" && !slices.Contains(labels, any(label)) {
			labels = append(labels, label)
		}
	}
	return labels
}

// screenWay puts what to do after an unmet expectation or a label that was not there: a look has nothing to add to an answer that has the
// screen in it. A way that the verb gave itself (a part of the screen was not read, the app ended, two of that name) stays.
func screenWay(result, first map[string]any) {
	kind := runjson.Text(result["error"])
	if kind != "expectation" && kind != "not-found" {
		return
	}
	next, device := runjson.Text(result["next"]), ""
	if words := strings.Fields(next); len(words) > 2 && words[1] == "--device" { // the step names the phone
		device = words[2]
	}
	usual, hint := nextstep.OfKind(kind, "").Said(device), runjson.Text(result["hint"])
	screen, seen := result["screen"].(map[string]any)
	if !seen {
		return
	}
	theirs := next != usual.Next || hint != usual.Hint && hint != "the visible labels" // the verb's own way
	closest, _ := first["closest"].([]any)
	// The error says more than a look, also when the screen has more labels than are here; and more than any way of a verb that met its page.
	if has(result, "js_error") && (!theirs && len(closest) == 0 || errorPageOpen(first)) {
		delete(result, "next")
		delete(result, "or")
		said, _ := result["js_error"].(map[string]any)
		call, _ := result["failed_call"].(map[string]any)
		result["hint"] = errorHint(said, call)
		return
	}
	if theirs || has(screen, "labels_total") {
		return
	}
	delete(result, "next")
	if kind == "not-found" {
		delete(result, "or")
		result["hint"] = "the screen is in this answer; a label that comes late needs a d.wait(LABEL) before the call"
		return
	}
	still, told := runjson.Number(first["still_app_ms"]) // a phone whose clock runs at another rate does not tell it
	switch {
	case len(closest) != 0:
		result["hint"] = "the app shows another text: mend the app, or what the script expects; an app that is still at work needs a longer timeout"
	case !told:
		result["hint"] = "the screen is in this answer; an app that is still at work needs a longer timeout"
	case still >= restMS:
		result["hint"] = "the screen stands still, and it is in this answer; an app that waits for a server needs a longer timeout"
	default:
		result["hint"] = "the screen was still changing, if only its clock: an app that is still at work needs a longer timeout"
	}
}

// errorHint is what to do about the app's JavaScript error. Some have no place that anybody knows: of a package alone, or of a React Native
// whose debugger tells no second caller. Then the words are what to look for, and what the step called is where.
func errorHint(said, call map[string]any) string {
	const cause = "the app had a JavaScript error (js_error), most often the cause: "
	if has(said, "at") {
		return cause + "mend it at its place, then run this again"
	}
	where := ""
	if target := runjson.Text(call["target"]); call["verb"] == "tap" && target != "" {
		where = ", first in what " + observe.PyRepr(target) + " calls"
	}
	return cause + "neither its packager nor the phone names a file for it, so look for its words in the project" + where + ", then run this again"
}

// restMS is how long nothing on the screen must have moved to say that it stands still.
const restMS = 1000

// scriptPath is the verb of a call as a script writes it: device_open_url is device.openUrl, state-save state.save, inspect status.
func scriptPath(verb string) string {
	if verb == "inspect" {
		return "status"
	}
	words := strings.Split(strings.ReplaceAll(verb, "-", "_"), "_")
	if len(words) == 1 {
		return verb
	}
	for i := 2; i < len(words); i++ {
		if words[i] != "" {
			words[i] = strings.ToUpper(words[i][:1]) + words[i][1:]
		}
	}
	return words[0] + "." + strings.Join(words[1:], "")
}

// stepsText is the line of a run that went well.
func stepsText(calls int, wallMS json.Number) string {
	ms, _ := wallMS.Float64()
	steps := strconv.Itoa(calls) + " steps"
	if calls == 1 {
		steps = "1 step"
	}
	return fmt.Sprintf("Done: %s in %.1f s", steps, ms/1000)
}
