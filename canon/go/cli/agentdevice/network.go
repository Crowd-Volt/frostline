package agentdevice

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"strings"
)

const (
	networkCalls     = 25 // entries of a dump, as agent-device has it
	networkCallsMost = 200
	networkBodyBytes = 2048 // of one body, as agent-device cuts it
	networkFailures  = 5    // failures told in words: the client prints no error of an entry
)

var networkModes = []string{"summary", "headers", "body", "all"}

// netCall is a call as `net calls` tells it, in its list or in full. Passwords, tokens and cookies are hidden by the core.
type netCall struct {
	SentHeaders map[string]string `json:"sent_headers"`
	Headers     map[string]string `json:"headers"`
	MS          *float64          `json:"ms"`
	ID          string            `json:"id"`
	Method      string            `json:"method"`
	URL         string            `json:"url"`
	Error       string            `json:"error"`
	Sent        string            `json:"sent"`
	SentNote    string            `json:"sent_note"`
	Body        string            `json:"body"`
	BodyNote    string            `json:"body_note"`
	Status      int               `json:"status"`
	Fake        int               `json:"fake"`
}

// cmdNetwork lists the app's HTTP calls, oldest first. The app itself notes them (net calls), so no log line has to be parsed.
func cmdNetwork(ctx context.Context, a *Adapter, _ *session, p *commandParams) (any, error) {
	limit, mode, refused := networkAsked(p)
	if refused != nil {
		return nil, refused
	}
	out, err := a.call(ctx, "net calls", map[string]any{"last": limit})
	if err != nil {
		return nil, err
	}
	var got struct {
		Record  string    `json:"record"`
		Calls   []netCall `json:"calls"`
		NotSeen []string  `json:"not_seen"`
		Total   int       `json:"total"`
	}
	if json.Unmarshal(out, &got) != nil {
		return nil, &rpcError{Code: codeFailed, Message: "the app's calls could not be read"}
	}
	entries, failures := []map[string]any{}, []string{}
	for i := range got.Calls {
		call := &got.Calls[i]
		if call.Error != "" && len(failures) < networkFailures {
			failures = append(failures, call.Method+" "+clip(call.URL, 200)+" failed: "+call.Error)
		}
		entry := call.entry(i + 1)
		if mode != "summary" {
			full, err := a.fullCall(ctx, call.ID)
			if err != nil {
				return nil, err
			}
			full.detail(entry, mode)
		}
		entries = append(entries, entry)
	}
	notes := slices.Concat([]string{"the record of calls: " + got.Record}, failures, got.NotSeen)
	if got.Record != "from the app's start" {
		notes = append(notes, "open APP --relaunch starts the app again with a record from its first call")
	}
	return map[string]any{"entries": entries, "active": true, "state": "active", "backend": deviceBackend, "include": mode,
		"matchedLines": len(entries), "scannedLines": got.Total, "notes": notes,
		"limits": map[string]int{"maxEntries": limit, "maxPayloadChars": networkBodyBytes, "maxScanLines": got.Total}}, nil
}

// networkAsked reads `network [dump|log] [LIMIT] [MODE]`; the mode may come as --include instead.
func networkAsked(p *commandParams) (limit int, mode string, refused *rpcError) {
	words := append(slices.Clone(p.Positionals), "", "", "")
	if action := strings.ToLower(words[0]); len(p.Positionals) > 3 || action != "" && action != "dump" && action != "log" {
		return 0, "", invalid("network takes dump or log, a number of calls, and summary, headers, body or all", "invalid_args")
	}
	limit = networkCalls
	if words[1] != "" {
		n, err := strconv.Atoi(words[1])
		if err != nil || n < 1 || n > networkCallsMost {
			return 0, "", invalid("network takes 1 to 200 calls", "invalid_args")
		}
		limit = n
	}
	mode, flag := strings.ToLower(words[2]), strings.ToLower(flagString(p, "networkInclude"))
	if mode != "" && flag != "" && mode != flag {
		return 0, "", invalid("network was asked for "+clip(mode, 20)+" and for "+clip(flag, 20), "invalid_args")
	}
	if mode == "" {
		mode = flag
	}
	if mode == "" {
		mode = "summary"
	}
	if !slices.Contains(networkModes, mode) {
		return 0, "", invalid("network includes summary, headers, body or all", "invalid_args")
	}
	return limit, mode, nil
}

func (a *Adapter) fullCall(ctx context.Context, id string) (*netCall, error) {
	out, err := a.call(ctx, "net calls", map[string]any{"id": id})
	if err != nil {
		return nil, err
	}
	var got struct {
		Call netCall `json:"call"`
	}
	if json.Unmarshal(out, &got) != nil {
		return nil, &rpcError{Code: codeFailed, Message: "the app's call could not be read"}
	}
	return &got.Call, nil
}

func (c *netCall) entry(n int) map[string]any {
	entry := map[string]any{"method": c.Method, "url": c.URL, "packetId": c.ID, "line": n}
	raw := c.Method + " " + c.URL
	if c.Status != 0 {
		entry["status"] = c.Status
		raw += " " + strconv.Itoa(c.Status)
	}
	if c.MS != nil {
		entry["durationMs"] = *c.MS
		raw += fmt.Sprintf(" %g ms", *c.MS)
	} else {
		raw += " still runs"
	}
	if c.Error != "" {
		raw += " failed: " + c.Error
	}
	if c.Fake != 0 {
		raw += " (answered by net fake)"
	}
	entry["raw"] = raw
	return entry
}

// detail adds the headers and the bodies that were asked for.
func (c *netCall) detail(entry map[string]any, mode string) {
	if mode != "body" && len(c.SentHeaders) != 0 {
		entry["requestHeaders"] = c.SentHeaders
	}
	if mode != "body" && len(c.Headers) != 0 {
		entry["responseHeaders"] = c.Headers
	}
	if mode == "headers" {
		return
	}
	for _, body := range []struct{ name, text, note string }{{"requestBody", c.Sent, c.SentNote}, {"responseBody", c.Body, c.BodyNote}} {
		switch text := cutText(body.text, networkBodyBytes); {
		case len(text) < len(body.text):
			entry[body.name] = text + "... (cut)"
		case text != "":
			entry[body.name] = text
		case body.note != "":
			entry[body.name] = "<" + body.note + ">"
		}
	}
}
