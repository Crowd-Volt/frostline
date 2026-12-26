//go:build linux

package run

import (
	"context"
	"encoding/json"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/codemode/runjson"
	"frostline/internal/metrolog"
	"frostline/internal/sampler"
)

const (
	// jsErrorWait bounds how long a failed run waits for the word about the app's JavaScript error.
	jsErrorWait = 2 * time.Second
	// jsErrorLate is how long it waits for the packager to write the error that the screen shows already: Expo looks up its place first.
	jsErrorLate = time.Second
	jsErrorPoll = 50 * time.Millisecond
	// placedRows is how many of the device's own newest rows are looked through for the place of an error.
	placedRows = "20"
	// ownRows is how many of them are looked through for an error that may be another phone's.
	ownRows = "60"
)

// jsError is the last JavaScript error of the app since it was loaded, for the answer of a run that failed: the field js_error, or
// unsure_js_error where the error may be another phone's or is from before the script; none when there is none. It is the app of the phone
// that the failed call was for (first), else the run's own. The run's own time may be over by then. An error that the screen shows is
// waited for.
func (b *Broker) jsError(ctx context.Context, first map[string]any) map[string]any {
	device, late := b.deviceOf(&call{device: runjson.Text(first["on"])}), errorPageOpen(first)
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), jsErrorWait)
	defer cancel()
	from := b.consoleLog(ctx, device)
	if from.Path == "" {
		return nil
	}
	b.mu.Lock()
	mark, looked, anew := b.marks[from.Path], b.marked[device], b.anew[device]
	b.mu.Unlock()
	if anew {
		mark = nil
	} else if mark == nil && looked { // the look before the first step ran out of its time
		if mark = metrolog.MarkOf(from.Path, time.Now()); mark != nil {
			mark = mark.Since(b.started)
		}
	}
	phone, own := b.phone(ctx, device, first)
	var last *metrolog.Error
	var unsure *metrolog.Unsure
	look := func(context.Context) (done bool, err error) {
		last, unsure, err = from.Last(mark, phone)
		return last != nil || !late, err //nolint:wrapcheck // it only ends the wait
	}
	bounded, end := context.WithTimeout(ctx, jsErrorLate)
	defer end()
	_ = sampler.Until(bounded, sampler.ForeignServer, jsErrorPoll, look)
	return b.errorFields(ctx, device, &from, last, unsure, own)
}

// errorFields are js_error or unsure_js_error as an answer has them, with the file and the line where anybody knows them.
func (b *Broker) errorFields(ctx context.Context, device string, from *metrolog.Source, last *metrolog.Error, unsure *metrolog.Unsure, own func() []metrolog.Own) map[string]any {
	switch {
	case last != nil:
		if from.Shared() {
			from.Placed(ctx, last, own)
		}
		said, _ := plainJSON(last).(map[string]any)
		return map[string]any{"js_error": b.placed(ctx, device, said, own)}
	case unsure != nil:
		from.Placed(ctx, &unsure.Error, own)
		return map[string]any{"unsure_js_error": plainJSON(unsure)}
	}
	return nil
}

// markWait bounds the look at the packager's log before a script's first step on a phone.
const markWait = 300 * time.Millisecond

// startMark is markConsole of the run's own phone beside the start of its worker; the channel closes when it is done.
func (b *Broker) startMark(ctx context.Context) <-chan struct{} {
	done := make(chan struct{})
	go func() {
		defer close(done)
		b.markConsole(ctx, b.opts.Device)
	}()
	return done
}

// markConsole notes where the packager's log ends before the script's first step on a phone: what stands before it is no error of this script. The
// first step on another phone comes later than the script's start, so an error of that phone from in between is still this script's.
func (b *Broker) markConsole(ctx context.Context, device string) {
	b.mu.Lock()
	known := b.marked[device]
	b.marked[device] = true
	b.mu.Unlock()
	if known {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, markWait)
	defer cancel()
	from := b.consoleLog(ctx, device)
	mark := metrolog.MarkOf(from.Path, time.Now())
	if mark != nil && device != b.opts.Device {
		mark = mark.Since(b.started)
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if mark != nil && b.marks[from.Path] == nil {
		b.marks[from.Path] = mark
	}
}

// opened notes that the script itself opened the project on a phone: all that the app wrote since it was loaded is of this script. Where the
// project was open already nothing was loaded, and another phone that shares the log keeps its mark.
func (b *Broker) opened(device string, answer runjson.Object) {
	if runjson.Truthy(answer["already"]) || runjson.Text(answer["metro_log"]) == "" {
		return
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.anew[device] = true
}

// phone is what a phone itself has of an error: the screen of the failed call (first), what its app printed, its own log, and at last its
// screen now. Each is asked once at most, and only for an error that the packager's log leaves open.
func (b *Broker) phone(ctx context.Context, device string, first map[string]any) (phone metrolog.Phone, own func() []metrolog.Own) {
	seen := screenOfCall(first)
	own = sync.OnceValue(func() []metrolog.Own {
		if b.scoped || b.opts.Printed == nil {
			return nil
		}
		return b.opts.Printed(ctx, device)
	})
	logged := sync.OnceValue(func() []string {
		return metrolog.Messages(runjson.Encode(b.ask(ctx, device, "logs", "--js", "--tail", ownRows)))
	})
	now := sync.OnceValue(func() []string {
		rows, _ := b.ask(ctx, device, "look", "--only", "all", "--broker-frame")["rows"].([]any)
		return texts(screenLabels(rows))
	})
	phone.Has = func(message string) bool {
		return metrolog.Tells(seen, message, own) || metrolog.Printed(own(), message) || len(seen) == 0 && metrolog.Tells(now(), message, own)
	}
	phone.Logged = func(message string) bool { return metrolog.InLog(logged(), message) }
	phone.Shows = func(message string) bool {
		there, shown := metrolog.OnScreen(seen, message)
		if !there && len(seen) == 0 {
			_, shown = metrolog.OnScreen(now(), message)
		}
		return shown
	}
	phone.When = func(message string) time.Time { return metrolog.WhenOf(own(), message) }
	return phone, own
}

// ask is one call of Frostline's own on a phone, which the script does not see.
func (b *Broker) ask(ctx context.Context, device string, words ...string) map[string]any {
	argv := []string{"--json"}
	if device != "" {
		argv = append(argv, "--device", device)
	}
	reply, _ := b.opts.Caller.Call(ctx, slices.Concat(argv, words), CallOptions{MaxSeconds: jsErrorWait.Seconds()}).(map[string]any)
	return reply
}

// screenOfCall are the labels of the screen in the answer of a failed call.
func screenOfCall(first map[string]any) []string {
	screen, _ := first["screen"].(map[string]any)
	labels, _ := screen["labels"].([]any)
	rows, _ := first["rows"].([]any)
	return texts(append(screenLabels(rows), labels...))
}

func texts(labels []any) []string {
	out := make([]string, len(labels))
	for i, label := range labels {
		out[i] = runjson.Text(label)
	}
	return out
}

// placed is a JavaScript error with its file and line. The packager writes some without them. That of an app that died while it started has
// its frames in the device's own log, and the project's session knows their lines (Places); that of a promise that nothing waited for, and
// any other that the app printed, the app itself still has (own).
func (b *Broker) placed(ctx context.Context, device string, said map[string]any, own func() []metrolog.Own) map[string]any {
	message := runjson.Text(said["message"])
	if message == "" || has(said, "at") {
		return said
	}
	if line := b.placedLine(ctx, device, message); line != nil {
		return merged(said, pick(line, "at", "code"))
	}
	at, code := metrolog.PlaceOf(ctx, own(), message)
	if at == "" {
		return said
	}
	place := map[string]any{"at": at}
	if code != "" {
		place["code"] = code
	}
	return merged(said, place)
}

// placedLine is the line of the device's own log that has the error with its place, nil for none.
func (b *Broker) placedLine(ctx context.Context, device, message string) map[string]any {
	if b.opts.Places == nil {
		return nil
	}
	var log struct {
		Lines []map[string]any `json:"lines"`
	}
	lines, err := json.Marshal(map[string]any{"lines": b.ask(ctx, device, "logs", "--js", "--tail", placedRows)["lines"]}) // as Places looks for the frames in it
	if err != nil || json.Unmarshal(b.opts.Places(ctx, device, lines), &log) != nil {
		return nil
	}
	for _, line := range slices.Backward(log.Lines) {
		if has(line, "at") && metrolog.Short(runjson.Text(line["message"])) == message {
			return line
		}
	}
	return nil
}

// What stands beside the message on React Native's own page of an error (metrolog.Page): code beside the place, "sent.tsx (11:52)", "Call
// Stack", "onPress, Plant.tsx:20:75", or on the red page of an app that died while it started the bundle's frames, "metroRequire,
// &platform=ios...".
var (
	pageCodeRx  = regexp.MustCompile(`^\x{200e}?\s*(>?)\s*([0-9]*) \| ?(.*)$`)
	pagePlaceRx = regexp.MustCompile(`^(\S+\.(?:tsx?|jsx)) \(([0-9]+):[0-9]+\)$`) // a package's file is most often plain JavaScript
	pageFrameRx = regexp.MustCompile(`^(?:(.+), )?(?:\S+\.\w+:[0-9]+(?::[0-9]+)?|\S*[?&]platform=ios\S*)$`)
	pageMoreRx  = regexp.MustCompile(`^See [0-9]+ more frames?$`)
	pageElement = regexp.MustCompile(`^<[\w.]+ />$`)
	pageWords   = []string{"Source", "Sources", "Call Stack", "Component Stack", "Dismiss", "Minimize", "Copy", "!",
		"Dismiss (ESC)", "Reload (\u2318R)", "Copy (\u2325\u2318C)", "Extra Info (\u2318E)"} //nolint:gochecknoglobals // a constant list
	jsErrorFirst = []string{"why_unsure", "message", "at", "code"} //nolint:gochecknoglobals // a constant list
)

// screenHeads is how the list of the screen begins that an unmet expectation's message ends with.
const screenHeads = " Screen shows: "

// errorPageOpen says whether the screen of a failed call shows React Native's page of an error.
func errorPageOpen(first map[string]any) bool {
	return slices.ContainsFunc(screenOfCall(first), metrolog.Page)
}

// besideTheStep makes a failed answer tell the app's JavaScript error once, in js_error: the error's page on the screen says it a second time,
// with its code and its stack, and the message lists that page a third time. What the page knows and the packager's log has not (a plain
// Expo app's log has no place) goes into js_error; the app's own labels stay, also those that have the error's words in them.
func besideTheStep(result map[string]any) {
	said, _ := result["js_error"].(map[string]any)
	screen, _ := result["screen"].(map[string]any)
	labels, _ := screen["labels"].([]any)
	message := runjson.Text(said["message"])
	names := func(label any) bool { return metrolog.Labelled(runjson.Text(label), message) }
	open := slices.ContainsFunc(labels, func(label any) bool { return metrolog.Page(runjson.Text(label)) })
	small := slices.Contains(labels, any("!"))
	if !open && !small || !slices.ContainsFunc(labels, names) {
		return
	}
	if open && !has(said, "at") {
		result["js_error"] = merged(said, pagePlace(labels))
	}
	frames := pageFrames(labels)
	kept := slices.DeleteFunc(slices.Clone(labels), func(label any) bool {
		line := runjson.Text(label)
		return names(label) || line == "!" || open && (slices.Contains(pageWords, line) || slices.Contains(frames, line) || pageCodeRx.MatchString(line) ||
			pagePlaceRx.MatchString(line) || pageFrameRx.MatchString(line) || pageMoreRx.MatchString(line) || pageElement.MatchString(line))
	})
	result["screen"] = merged(screen, map[string]any{"labels": kept})
	if step, _, listed := strings.Cut(runjson.Text(result["message"]), screenHeads); listed {
		result["message"] = step
	}
}

// upDied makes the answer of an `up` whose app died of a JavaScript error tell it once: `rn up` alone has it in its message and its place in
// the next step, and here both stand in js_error right behind the message.
func upDied(result map[string]any) {
	said, _ := result["js_error"].(map[string]any)
	message, at := runjson.Text(said["message"]), runjson.Text(said["at"])
	if result["error"] != "js-error" || message == "" {
		return
	}
	head, rest, named := strings.Cut(runjson.Text(result["message"]), " an error: ")
	end := strings.LastIndex(rest, ". The phone")
	if !named || end < 0 || !strings.Contains(rest[:end], message) {
		return
	}
	result["message"] = head + " a JavaScript error" + rest[end:]
	if at != "" {
		result["hint"] = strings.Replace(runjson.Text(result["hint"]), "mend "+at+" first", "mend it first", 1)
	}
}

// pagePlace is the place that the page of an error names, and that line's code: both or neither.
func pagePlace(labels []any) map[string]any {
	for _, label := range labels {
		place := pagePlaceRx.FindStringSubmatch(runjson.Text(label))
		if place == nil {
			continue
		}
		for _, beside := range labels {
			if code := pageCodeRx.FindStringSubmatch(runjson.Text(beside)); len(code) == 4 && code[1] == ">" && code[2] == place[2] {
				return map[string]any{"at": place[1] + ":" + place[2], "code": strings.TrimSpace(code[3])}
			}
		}
		return nil // the first place is the error's; what follows are the components around it
	}
	return nil
}

// pageFrames are the names of the functions that the page lists beside their places: "onPress" of "onPress, Plant.tsx:20:75".
func pageFrames(labels []any) []string {
	var names []string
	for _, label := range labels {
		if frame := pageFrameRx.FindStringSubmatch(runjson.Text(label)); len(frame) == 2 && frame[1] != "" {
			names = append(names, frame[1])
		}
	}
	return names
}
