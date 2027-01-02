package agentdevice

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/service"
)

// logCore is a core with an app's log and its calls; a read from a cursor gives at most window bytes, as the core's does.
type logCore struct {
	run    string
	text   string
	calls  []string
	window int
}

func (c *logCore) Call(_ context.Context, verb string, args json.RawMessage, _ []byte) (Reply, error) {
	c.calls = append(c.calls, verb+" "+string(args))
	name, sent, err := onWire(verb, args)
	if err == nil {
		_, err = service.SchemaDecoder(fakeCatalog, string(name))(sent) // as the core decodes what the front sends
	}
	if err != nil {
		return Reply{}, err
	}
	var a struct {
		Cursor *int   `json:"cursor"`
		ID     string `json:"id"`
		Tail   int    `json:"tail"`
		All    bool   `json:"all"`
	}
	_ = json.Unmarshal(args, &a)
	if verb == "net calls" {
		return netReply(a.ID), nil
	}
	if verb != "logs" {
		return refusedReply("usage", "this core has logs and net calls"), nil
	}
	whole := strings.LastIndexByte(c.text, '\n') + 1
	part, end := c.text[:whole], whole
	if a.Cursor != nil {
		part = c.text[min(*a.Cursor, whole):whole]
		part = part[:strings.LastIndexByte(part[:min(len(part), c.window)], '\n')+1]
		end = *a.Cursor + len(part)
	}
	lines := []string{}
	for line := range strings.Lines(part) {
		if a.All || !strings.HasPrefix(line, "darling: ") {
			lines = append(lines, strings.TrimSuffix(line, "\n"))
		}
	}
	if a.Tail > 0 {
		lines = lines[max(0, len(lines)-a.Tail):]
	}
	out := map[string]any{"ok": true, "lines": lines, "cursor": end, "size": len(c.text), "read_source": map[string]any{"run": c.run}}
	if a.Cursor == nil {
		out["logger"] = "Logger lines are off"
	}
	return reply(out), nil
}

// netReply are the calls of the app: one that worked, one that did not, and one that still runs.
func netReply(id string) Reply {
	long := `{"items":"` + strings.Repeat("é", 2000) + `"}`
	calls := []map[string]any{
		{"id": "1", "method": "GET", "url": "https://api.example.test/items", "status": 200, "ms": 12.5, "size": len(long)},
		{"id": "2", "method": "POST", "url": "https://api.example.test/login", "ms": 3.0, "error": "-1009 notConnectedToInternet: offline", "fake": 1},
		{"id": "3", "method": "GET", "url": "https://api.example.test/slow", "running": true},
	}
	switch id {
	case "":
		return reply(map[string]any{"ok": true, "calls": calls, "total": 7, "record": "since 10:00:00Z", "not_seen": []string{"web sockets: 1"}})
	case "1":
		calls[0]["sent_headers"], calls[0]["headers"] = map[string]string{"Authorization": "(hidden)"}, map[string]string{"Content-Type": "application/json"}
		calls[0]["body"] = long
		return reply(map[string]any{"ok": true, "call": calls[0]})
	case "2":
		calls[1]["sent"], calls[1]["body_note"] = `{"user":"kim","password":"(hidden)"}`, "not shown: a picture"
		return reply(map[string]any{"ok": true, "call": calls[1]})
	}
	return reply(map[string]any{"ok": true, "call": calls[2]})
}

func logRig(core Core) (*Adapter, func(t *testing.T, command string, words ...string) (map[string]any, *rpcError)) {
	a := NewAdapter(core, "d1", nil, nil)
	return a, func(t *testing.T, command string, words ...string) (map[string]any, *rpcError) {
		t.Helper()
		out, err := a.command(t.Context(), &commandParams{Session: "s", Command: command, Positionals: words}, "")
		var refused *rpcError
		if err != nil && !errors.As(err, &refused) {
			t.Fatalf("%s %v: %v", command, words, err)
		}
		b, _ := json.Marshal(out)
		var data map[string]any
		_ = json.Unmarshal(b, &data)
		return data, refused
	}
}

func raws(page map[string]any) []string {
	out := []string{}
	entries, _ := page["entries"].([]any)
	for _, e := range entries {
		raw, _ := at(e, "raw").(string)
		out = append(out, raw)
	}
	return out
}

func text(v any) string { s, _ := v.(string); return s }

// Every line comes once and in order, whatever the size of a page and of a read of the core, while the app goes on to log.
func TestTheLogIsReadInPages(t *testing.T) {
	for _, window := range []int{90, 200, 1 << 20} {
		for _, limit := range []string{"1", "7", "500"} {
			core := &logCore{run: "r1", window: window}
			want := []string{}
			say := func(from, to int) {
				for i := from; i < to; i++ {
					want = append(want, fmt.Sprintf("line %d", i))
					core.text += fmt.Sprintf("line %d\ndarling: noise of the runtime\n\n", i)
				}
			}
			say(0, 30)
			_, run := logRig(core)
			var got []string
			cursor := ""
			for pages := 0; ; pages++ {
				page, refused := run(t, "logs", "read", limit, cursor)
				if refused != nil || pages > 200 {
					t.Fatalf("window %d, limit %s: page %d: %v", window, limit, pages, refused)
				}
				got = append(got, raws(page)...)
				if pages == 2 {
					say(30, 33)
					core.text += "half a li"
				}
				cursor = text(page["nextCursor"])
				if cursor == "" {
					if cursor = text(page["endCursor"]); len(want) == 33 && len(got) >= 33 || pages < 2 {
						if pages < 2 {
							continue
						}
						break
					}
				}
			}
			if !slices.Equal(got, want) {
				t.Errorf("window %d, limit %s: got %d lines %q, want %d", window, limit, len(got), got, len(want))
			}
			core.text += "ne\n"
			if page, _ := run(t, "logs", "read", "5", cursor); !slices.Equal(raws(page), []string{"half a line"}) {
				t.Errorf("window %d, limit %s: after the end: %q", window, limit, raws(page))
			}
		}
	}
}

func TestMarkAndClearArePlaces(t *testing.T) {
	core := &logCore{run: "r1", text: "old\n", window: 1 << 20}
	a, run := logRig(core)
	mark, _ := run(t, "logs", "mark", "before", "the", "tap")
	core.text += "2027-01-02 11:06:13.111 My App[12:34ab] tapped\n"
	page, refused := run(t, "logs", "read", "", text(mark["cursor"]))
	if refused != nil || len(raws(page)) != 1 {
		t.Fatalf("after the mark: %v %v", page, refused)
	}
	entry := page["entries"].([]any)[0] //nolint:errcheck,forcetypeassert // one line above
	for name, want := range map[string]any{"kind": "log", "timestamp": "2027-01-02 11:06:13.111", "process": "My App", "pid": 12.0, "message": "tapped"} {
		if at(entry, name) != want {
			t.Errorf("%s is %v, want %v", name, at(entry, name), want)
		}
	}
	if _, refused = run(t, "logs", "clear"); refused != nil {
		t.Fatal(refused)
	}
	core.text += "new\n"
	if page, _ = run(t, "logs", "read"); !slices.Equal(raws(page), []string{"new"}) {
		t.Errorf("after clear: %q", raws(page))
	}
	copied, _ := run(t, "logs", "path")
	artifacts, _ := copied["artifacts"].([]any)
	if len(artifacts) != 1 || copied["path"] != "app-d1.log" {
		t.Fatalf("path: %v", copied)
	}
	if data, ok := a.artifacts.take(text(at(artifacts[0], "artifactId"))); !ok || !bytes.Equal(data, []byte("new\n")) {
		t.Errorf("the copy holds %q", data)
	}
	if notes, _ := copied["notes"].([]any); len(notes) != 1 || notes[0] != "Logger lines are off" {
		t.Errorf("notes: %v", copied["notes"])
	}

	core.run, core.text = "r2", "fresh\n" // the app was started again
	_, refused = run(t, "logs", "read", "", text(mark["cursor"]))
	if refused == nil || refused.Reason != cursorExpired {
		t.Fatalf("a cursor of the log before: %v", refused)
	}
	if page, refused = run(t, "logs", "read", "", text(refused.Details["earliestCursor"])); refused != nil || !slices.Equal(raws(page), []string{"fresh"}) {
		t.Errorf("from the earliest cursor: %q %v", raws(page), refused)
	}
	if page, _ = run(t, "logs", "read"); !slices.Equal(raws(page), []string{"fresh"}) {
		t.Errorf("the clear of the log before holds for the new one: %q", raws(page))
	}
}

func TestALongLineAndALongLogAreCut(t *testing.T) {
	core := &logCore{run: "r1", text: strings.Repeat("é", logLineBytes) + "\n" + strings.Repeat(strings.Repeat("x", 4000)+"\n", 100), window: 1 << 20}
	_, run := logRig(core)
	page, _ := run(t, "logs", "read", "500")
	lines := raws(page)
	if first := page["entries"].([]any)[0]; len(lines[0]) != logLineBytes || at(first, "clipped") != true { //nolint:errcheck,forcetypeassert // the log has lines
		t.Errorf("the long line has %d bytes: %v", len(lines[0]), at(first, "clipped"))
	}
	if size := len(strings.Join(lines, "")); size > logPageBytes || size < logPageBytes-5000 || page["nextCursor"] == nil {
		t.Errorf("a page of %d bytes", size)
	}
}

func TestLogsAndNetworkRefuseWhatTheyDoNotKnow(t *testing.T) {
	core := &logCore{run: "r1", window: 1 << 20}
	_, run := logRig(core)
	for _, words := range [][]string{{"logs", "tail"}, {"logs", "read", "0"}, {"logs", "read", "501"}, {"logs", "read", "5", "12"}, {"logs", "read", "5", "", "x"},
		{"logs", "read", "5", "0123456789ab-99999999999999999999-0"}, {"network", "probe"}, {"network", "dump", "201"}, {"network", "dump", "5", "cookies"}} {
		if _, refused := run(t, words[0], words[1:]...); refused == nil || refused.Code != codeInvalidArgs {
			t.Errorf("%v: %v", words, refused)
		}
	}
	if len(core.calls) != 0 {
		t.Errorf("a refusal reached the core: %q", core.calls)
	}
}

func TestNetworkTellsTheAppsCalls(t *testing.T) {
	core := &logCore{}
	_, run := logRig(core)
	data, refused := run(t, "network", "dump", "3")
	if refused != nil {
		t.Fatal(refused)
	}
	want := []string{"GET https://api.example.test/items 200 12.5 ms",
		"POST https://api.example.test/login 3 ms failed: -1009 notConnectedToInternet: offline (answered by net fake)", "GET https://api.example.test/slow still runs"}
	if got := raws(data); !slices.Equal(got, want) {
		t.Errorf("got %q", got)
	}
	notes := fmt.Sprint(data["notes"])
	for _, part := range []string{"since 10:00:00Z", "/login failed: -1009", "web sockets: 1", "--relaunch"} {
		if !strings.Contains(notes, part) {
			t.Errorf("the notes do not say %q: %s", part, notes)
		}
	}
	if !slices.Equal(core.calls, []string{`net calls {"last":3}`}) {
		t.Errorf("a summary asked the core for %q", core.calls)
	}
	data, _ = run(t, "network", "dump", "3", "all")
	entries, _ := data["entries"].([]any)
	if len(entries) != 3 {
		t.Fatalf("all: %v", data)
	}
	body := text(at(entries[0], "responseBody"))
	if head, ok := strings.CutSuffix(body, "... (cut)"); !ok || len(head) > networkBodyBytes || strings.ContainsRune(head, '�') {
		t.Errorf("the long body came as %d bytes", len(body))
	}
	if at(entries[0], "requestHeaders") == nil || text(at(entries[1], "requestBody")) == "" || at(entries[1], "responseBody") != "<not shown: a picture>" {
		t.Errorf("all: %v", entries)
	}
	data, _ = run(t, "network", "log", "3", "headers")
	if entries, _ = data["entries"].([]any); len(entries) != 3 || at(entries[0], "responseBody") != nil || at(entries[0], "responseHeaders") == nil {
		t.Errorf("headers: %v", entries)
	}
}

// The core serves the commands of `net` as one verb, and knows none called "net calls".
func TestNetCallsGoAsTheCoresVerb(t *testing.T) {
	var sent wire.Call
	core := &FrontCore{Device: "d1", Send: func(_ context.Context, call *wire.Call, streams local.Streams, _ local.ArtifactSink) (wire.Exit, error) {
		sent = *call
		_, err := io.WriteString(streams.Stdout, `{"ok":true}`)
		return wire.Exit{}, err
	}}
	if _, err := core.Call(t.Context(), "net calls", json.RawMessage(`{"last":3}`), nil); err != nil {
		t.Fatal(err)
	}
	if sent.Verb != "net" || string(sent.Args) != `{"action":"calls","last":3}` {
		t.Errorf("sent %s %s", sent.Verb, sent.Args)
	}
	if _, err := core.Call(t.Context(), "net calls", json.RawMessage(`{"lost":3}`), nil); err == nil {
		t.Error("an argument that net calls does not have was sent")
	}
}
