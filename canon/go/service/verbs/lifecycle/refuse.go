package lifecycleverbs

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// refuseApp is frostline_core's Fail for a refusal of the caller's app, for the verb cmd: the JSON object on stdout with its
// class, the human words on stderr, and the exit of its class (usage and permission 2, busy 4, not-found 7, stage 125). extra
// is what the class adds to the object (the names `remove` could not find among).
func (r *Reads) refuseApp(c *service.Request, cmd string, started time.Time, e *ports.AppError, extra map[string]any) (service.Reply, error) {
	exit, code := 2, wire.CodeUsage
	switch e.Class {
	case "permission":
		code = wire.CodeDenied
	case "stage":
		exit = 125
	case "busy":
		exit, code = 4, wire.CodeBusy
	case "not-found":
		exit, code = 7, wire.CodeDeviceFailure
	}
	next := e.Next
	if next == "" {
		next = "frostline " + cmd + " --help"
	}
	obj := map[string]any{"ok": false, "cmd": cmd, "error": e.Class, "message": e.What, "next": next,
		"ms": round1(float64(r.now().Sub(started).Microseconds()) / 1000)}
	if e.Why != "" {
		obj["why"] = e.Why
	}
	for k, v := range extra {
		obj[k] = v
	}
	body, err := json.Marshal(obj)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "could not encode "+cmd)
	}
	out, text := c.Stdout, string(body)+"\n"
	if c.Output != wire.OutputJSON {
		marks := status.UnicodeMarks
		if r.Marks != nil {
			marks = r.Marks(c)
		}
		why := e.Why
		if why == "" {
			why = hint(e.Class)
		}
		out, text = c.Stderr, strings.Join(failureLines(marks, e.What, why, next), "\n")+"\n"
	}
	if out != nil {
		_, _ = fmt.Fprint(out, text)
	}
	return service.Reply{Code: exit, Started: true, Err: &wire.Error{Code: code, Message: e.What, Effect: wire.EffectNone, Data: body}}, nil
}

// hint is frostline_human.HINTS' why for an error class that has one, whatever the verb: what the human text says when the
// error object does not (the JSON has no such key).
func hint(class string) string {
	switch class {
	case "busy":
		return "Another launch is using this box or device."
	case "not-found":
		return "Nothing on screen has that label."
	}
	return ""
}

// failureLines is frostline_human.failure: the sentence, why when the message does not say it, and the next step.
func failureLines(m status.Marks, message, why, next string) []string {
	text := strings.TrimSpace(message)
	if text == "" {
		text = "Something went wrong"
	}
	text = strings.ToUpper(text[:1]) + text[1:]
	if !strings.HasSuffix(text, ".") && !strings.HasSuffix(text, "?") && !strings.HasSuffix(text, "!") && !strings.HasSuffix(text, ")") {
		text += "."
	}
	lines := []string{m.Fail + " " + text}
	if why != "" && !strings.Contains(message, strings.TrimSuffix(why, ".")) {
		lines = append(lines, "  "+why)
	}
	return append(lines, "  Next:  "+next)
}
