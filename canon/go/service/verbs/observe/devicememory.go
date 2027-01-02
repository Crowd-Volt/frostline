package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/domain/appmemory"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device memory [start|stop|warn] [--who TYPE]`: which objects of the app nothing leads to any more, what stays behind after each round of the same
// steps, and who holds an object. The observer that the runtime loads into every app looks (runtime/linux-ui-observer/app_memory.m), in the app
// that runs: no build of its own and no switch at its start. The app stands still for a moment while it looks.

const (
	memoryAskWait  = 90 * time.Second // two looks, and the names of what was seen
	memoryNoteWait = 10 * time.Second
	memoryWhoMost  = 8
	memoryShown    = 12
)

// memory looks at the app's memory.
func (v *Verbs) memory(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device memory")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceMemoryArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device memory arguments")), nil
	}
	word := said(args.Change)
	switch {
	case word != "" && word != "start" && word != "stop" && word != "warn":
		return r.failed(fail("usage", "device memory takes start, stop, warn or nothing: device memory --who TYPE asks who holds the objects of a type").WithStep(nextstep.Help("device memory"))), nil
	case len(args.Who) > memoryWhoMost || word == "start" && len(args.Who) != 0:
		return r.failed(fail("usage", fmt.Sprintf("--who takes at most %d types, and not with start", memoryWhoMost)).WithStep(nextstep.Help("device memory"))), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device memory")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest {
		return r.failed(fail("unsupported", "A UI test runs on this device: device memory would look at the test's runner. Start the app with frostline up for it.").
			WithStep(nextstep.Help("device memory"))), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	if word == "start" {
		if _, f := memorySay(ctx, device, "memory-note", "", memoryNoteWait); f != nil {
			return r.failed(f), nil
		}
	}
	var warned *int64
	if word == "warn" {
		raw, f := memorySay(ctx, device, "memory-warn", "", memoryNoteWait)
		if f != nil {
			return r.failed(f), nil
		}
		var heap struct{ Bytes, Left int64 }
		if err := json.Unmarshal(raw, &heap); err != nil {
			return r.failed(fail("device-failed", "The app's answer to the memory warning cannot be read.")), nil
		}
		given := max(heap.Bytes-heap.Left, 0)
		warned = &given
	}
	asks := map[string]any{}
	if len(args.Who) != 0 {
		asks["who"] = args.Who
	}
	if word == "warn" { // no round: it may come right after a look, and a type that grows with each round would stand still for one
		asks["aside"] = true
	}
	if word == "stop" { // without rounds the app says so and does not stand still for a look
		asks["rounds"] = true
	}
	argument := ""
	if len(asks) != 0 {
		argument = string(encode(asks))
	}
	raw, f := memorySay(ctx, device, "memory-look", argument, memoryAskWait)
	if f != nil {
		if exited, record := device.AppExited(ctx); exited {
			f = urlAppGone(&session, record)
		}
		return r.failed(f), nil
	}
	report, err := appmemory.Read(raw)
	if err != nil {
		return r.failed(fail("device-failed", err.Error())), nil
	}
	if word == "stop" {
		if _, f = memorySay(ctx, device, "memory-end", "", memoryNoteWait); f != nil {
			return r.failed(f), nil
		}
	}
	out := r.remembered(word, report, len(args.Who) != 0)
	if warned != nil {
		out.set("given_back", *warned)
	}
	return r.finish(out), nil
}

func (r *run) remembered(word string, report *appmemory.Report, who bool) *object {
	out := newObject().set("ok", true).set("bytes", report.Bytes).set("blocks", report.Blocks).set("stood_still_ms", report.StoodMS).
		set("lost", report.Lost).set("system_lost", report.SystemLost)
	if report.Rounds > 0 {
		out.set("rounds", report.Rounds)
		if report.Stayed == nil {
			report.Stayed = []appmemory.Stayed{}
		}
		out.set("stayed", report.Stayed)
	}
	if who {
		if report.Holders == nil {
			report.Holders = []appmemory.Holder{}
		}
		out.set("holders", report.Holders)
		if len(report.Like) != 0 {
			out.set("like", report.Like)
		}
	}
	out.set("own", report.Own).set("largest", report.Largest)
	if len(report.Notes) != 0 {
		out.set("notes", report.Notes)
	}
	switch {
	case word == "start":
		return r.way(out, nextstep.Frostline("device", "memory").Hint("after each round of the same steps (open a page, go back); three rounds or more, the last with stop"))
	case word == "" && report.Rounds == 0 && len(report.Lost) == 0 && !who:
		return r.way(out, nextstep.Frostline("device", "memory", "start").Hint("then the same steps a few times: it finds what is still held but stays behind"))
	}
	return out
}

// memorySay sends the app's observer one command.
func memorySay(ctx context.Context, device ports.URLDevice, verb, argument string, wait time.Duration) (json.RawMessage, *service.Failure) {
	raw, err := device.Ask(ctx, verb, argument, wait, true)
	if err != nil {
		return nil, readFailure(err)
	}
	var said struct {
		Status string `json:"status"`
	}
	_ = json.Unmarshal(raw, &said)
	switch said.Status {
	case "ok":
		return raw, nil
	case "too-long":
		return nil, fail("timeout", "The look took longer than the app may stand still (10 s), so it was given up; the app goes on.").
			WithStep(nextstep.Frostline("device", "memory").Hint("when the machine is less busy"))
	case "not-running":
		return nil, fail("not-found", "No rounds are being counted in this app (a relaunch ends them).").WithStep(nextstep.Frostline("device", "memory", "start"))
	case "busy":
		return nil, fail("timeout", "The app's main thread was busy for five seconds: the memory warning waits there and comes when it is free.").
			WithStep(nextstep.Frostline("device", "profile").Hint("what it is busy with"))
	case "no-memory":
		return nil, fail("device-failed", "The app got no memory to look with; nothing was done.")
	}
	return nil, fail("unsupported", "The app's observer cannot look at its memory.").WithStep(oldKitNext)
}

func sizeOf(n int64) string {
	switch {
	case n >= 1e6:
		return fmt.Sprintf("%.1f MB", float64(n)/1e6)
	case n >= 1e3:
		return fmt.Sprintf("%.1f KB", float64(n)/1e3)
	}
	return fmt.Sprintf("%d bytes", n)
}

// memoryHuman is the answer in words.
func memoryHuman(reply *object) string {
	var m appmemory.Report
	var given int64
	for key, into := range map[string]any{"given_back": &given, "bytes": &m.Bytes, "blocks": &m.Blocks, "stood_still_ms": &m.StoodMS, "lost": &m.Lost, "system_lost": &m.SystemLost, "rounds": &m.Rounds,
		"stayed": &m.Stayed, "holders": &m.Holders, "like": &m.Like, "own": &m.Own, "notes": &m.Notes} {
		_ = json.Unmarshal(reply.values[key], into)
	}
	lines := []string{fmt.Sprintf("%s in %d blocks (the app stood still for %d ms)", sizeOf(m.Bytes), m.Blocks, m.StoodMS)}
	say := func(format string, args ...any) { lines = append(lines, fmt.Sprintf(format, args...)) }
	made := func(calls []string) {
		if len(calls) != 0 {
			say("      made in %s", strings.Join(calls, ", called by "))
		}
	}
	if reply.has("given_back") {
		say("at the memory warning the app gave back %s", sizeOf(given))
	}
	if len(m.Lost) == 0 {
		say("nothing of the app's own is lost")
	}
	for i := range m.Lost[:min(len(m.Lost), memoryShown)] {
		l := &m.Lost[i]
		say("LOST %d × %s, %s", l.Count, l.Type, sizeOf(l.Bytes))
		if len(l.Ring) != 0 {
			say("      they hold each other: %s → …", strings.Join(l.Ring, " → "))
		} else {
			say("      nobody holds them: given away and never taken back")
		}
		made(l.Made)
	}
	if m.SystemLost.Count > 0 {
		say("iOS itself lost %d blocks, %s", m.SystemLost.Count, sizeOf(m.SystemLost.Bytes))
	}
	if m.Rounds > 0 && len(m.Stayed) == 0 {
		say("%d rounds: no type of the app's own grew with each", m.Rounds)
	}
	for i := range m.Stayed[:min(len(m.Stayed), memoryShown)] {
		s := &m.Stayed[i]
		say("STAYS BEHIND %s: %s", s.Type, strings.Trim(strings.ReplaceAll(fmt.Sprint(s.Counts), " ", " → "), "[]"))
		made(s.Made)
	}
	if reply.has("holders") && len(m.Holders) == 0 {
		say("there is no object of that type%s", map[bool]string{true: "; like it: " + strings.Join(m.Like, ", ")}[len(m.Like) != 0])
	}
	for i := range m.Holders {
		h := &m.Holders[i]
		say("%d × %s held by", h.Count, h.Type)
		for _, by := range append(h.By, h.Begins) {
			say("      %s", by)
		}
	}
	if !reply.has("holders") {
		for i := range m.Own[:min(len(m.Own), memoryShown)] {
			say("  %6d × %s, %s", m.Own[i].Count, m.Own[i].Type, sizeOf(m.Own[i].Bytes))
		}
	}
	for _, note := range m.Notes {
		say("note: %s", note)
	}
	return strings.Join(lines, "\n")
}
