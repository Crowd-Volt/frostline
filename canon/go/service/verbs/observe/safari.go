package observeverbs

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"io"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Safari is the Browser of a core that serves `down` and `up`: it runs them, as the caller, for the one stop and the one start
// a web link may need. They are lent to the Pages slot when the lifecycle verbs are built.
type Safari struct {
	Pages *service.Lent
	// Has says whether the runtime the devices boot holds Safari (hostfacts.SafariProvided).
	Has func(context.Context) (provided, known bool)
}

var _ Browser = (*Safari)(nil)

// Provided says the runtime holds Safari; a box that cannot say is one whose start of Safari will.
func (s *Safari) Provided(ctx context.Context) (provided, known bool) {
	if s.Has == nil {
		return false, false
	}
	return s.Has(ctx)
}

// run is one of the lent verbs, called as the caller's own call with other arguments, and its answer's JSON object.
func (s *Safari) run(ctx context.Context, c *service.Request, handler service.Handler, verb, arguments string) (map[string]any, bool) {
	cat, err := schema.Commands()
	if handler == nil || err != nil {
		return nil, false
	}
	decode := service.SchemaDecoder(&cat, verb)
	if decode == nil {
		return nil, false
	}
	args, err := decode(json.RawMessage(arguments))
	if err != nil {
		return nil, false
	}
	var out bytes.Buffer
	sub := *c
	sub.Verb, sub.Args, sub.StandsIn = wire.VerbName(verb), args, true
	sub.Stdout, sub.Stderr, sub.Stdin = &out, io.Discard, bytes.NewReader(nil)
	sub.Output, sub.Reply, sub.TTY = wire.OutputJSON, wire.ReplyText, wire.TTY{}
	sub.Read, sub.Reads = nil, nil // the verdict is the caller's call, not the lent verb's
	sub.Track, sub.Previous, sub.InputFile, sub.InputApp, sub.LaunchSecrets = nil, nil, nil, nil, nil
	reply, err := handler(ctx, &sub)
	if err != nil {
		return nil, false
	}
	var answer map[string]any
	line := bytes.TrimSpace(out.Bytes())
	if at := bytes.LastIndexByte(line, '\n'); at >= 0 {
		line = line[at+1:]
	}
	if json.Unmarshal(line, &answer) != nil {
		if len(reply.Result) == 0 || json.Unmarshal(reply.Result, &answer) != nil {
			return nil, false
		}
	}
	return answer, true
}

// Switch stops the session and starts Safari with the webkit variant on the call's device (`down --session sid --timeout 25
// --wait --no-refill`, then `up safari --variant webkit --no-recipe`, with the session's localhost, device type, iOS and fold).
func (s *Safari) Switch(ctx context.Context, c *service.Request, session *ports.URLSession) (string, *BrowserRefusal) {
	posture := folded(ctx, session)
	stop, _ := json.Marshal(map[string]any{"session": session.ID, "timeout": 25, "wait": true, "no_refill": true, "why": "opening a URL in Safari"})
	ended, ok := s.run(ctx, c, s.Pages.Down(), "down", string(stop))
	if !ok || ended["ok"] != true || ended["not_current"] != nil && ended["not_current"] != false || ended["superseded_by"] != nil && ended["superseded_by"] != "" {
		return "", &BrowserRefusal{Stopped: true}
	}
	words := map[string]any{"target": "safari", "variant": "webkit", "no_recipe": true}
	if word := lifecycle.LocalhostWord(session.Variant); word != "" {
		words[word] = true
	}
	// the phone stays the one it is: its type, its iOS and how it is folded
	if kind := status.NamedDeviceType(session.Variant); kind != "" {
		words["device_type"] = kind
	}
	if key := lifecycle.RuntimeOf(session.Variant); key != "" {
		words["runtime"] = key
	}
	if posture = cmp.Or(folded(ctx, session), posture); posture != "" { // asked again: somebody may have folded it before it stopped
		words["posture"] = posture
	}
	up, _ := json.Marshal(words) //nolint:errchkjson // plain values
	started, ok := s.run(ctx, c, s.Pages.Up(), "up", string(up))
	if !ok {
		return "", &BrowserRefusal{Class: "launch-failed", Message: "Safari did not start."}
	}
	if started["ok"] != true {
		class, _ := started["error"].(string)
		message, _ := started["message"].(string)
		return "", &BrowserRefusal{Class: class, Message: message}
	}
	next, _ := started["session"].(string)
	return next, nil
}

func folded(ctx context.Context, session *ports.URLSession) string {
	if session.Posture == nil {
		return ""
	}
	return session.Posture(ctx)
}
