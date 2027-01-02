package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"path"
	"strings"

	"frostline/api/wire"
	"frostline/domain/flowsave"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/schema"
	"frostline/service"
)

// recordMost is how much of a run's call record `test save` reads, from its end: some thousand calls.
const recordMost = 8 << 20

// TestSave serves `frostline test save`: what was done on the device since its app was last started, as a flow that `test flow` runs.
// It reads the run's record of calls and asks nothing of the device, so it answers after `down` too.
func (v *Verbs) TestSave(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "test save")
	args, ok := service.TypedArguments(c.Args).(*schema.TestSaveArgs)
	if !ok {
		return r.failed(fail("usage", "invalid test save arguments")), nil
	}
	l := v.runCall(c, r)
	name, saved, f := l.runArg(ctx, "")
	if f != nil {
		return r.failed(f), nil
	}
	dir := path.Join(l.runsDir(), name)
	folder := runFolder{rc: &reportCall{logsCall: l}, ctx: ctx, dir: dir}
	record, _ := folder.read(model.NewGuestPath(dir), "agent-calls.jsonl", recordMost, true)
	if len(record) == recordMost { // it was longer: the first line may be the end of one
		_, record, _ = bytes.Cut(record, []byte("\n"))
	}
	var app string
	if saved != nil {
		app = bundleOf(saved.raw)
	}
	flow := flowsave.Write(app, record, args.All != nil && *args.All)
	if flow.Steps < 2 {
		return r.failed(fail("not-found", "Nothing was done on this device since its app was started: there is nothing to save.").
			WithStep(nextstep.Frostline("look").Hint("then tap, type and swipe; each call that works becomes a step"))), nil
	}
	if app == "" {
		flow.Notes = append(flow.Notes, "the app's bundle id is not known: write appId into its first lines")
	}
	out := said(args.Out)
	if out != "" && out != "-" {
		if f := handOver(c, flow.YAML); f != nil {
			return r.failed(f), nil
		}
	}
	reply := newObject().set("ok", true).set("app_id", nilIfEmpty(app)).set("steps", flow.Steps).set("checks", flow.Checks)
	if len(flow.Needs) != 0 {
		reply.set("needs", flow.Needs)
	}
	if len(flow.Notes) != 0 {
		reply.set("notes", flow.Notes)
	}
	if out == "" || out == "-" {
		return r.finish(reply.set("flow", string(flow.YAML))), nil
	}
	reply.set("out", out)
	return r.finish(r.way(reply, nextstep.Frostline("test", "flow", out).Hint("it runs on the app that is up"))), nil
}

// bundleOf is the bundle id of the app that a session's record names.
func bundleOf(raw []byte) string {
	var rec struct {
		App struct {
			Bundle string `json:"bundle_id"`
			Inner  struct {
				Bundle string `json:"bundle_id"`
			} `json:"app"`
		} `json:"app"`
	}
	_ = json.Unmarshal(raw, &rec)
	if rec.App.Bundle == "" {
		return rec.App.Inner.Bundle
	}
	return rec.App.Bundle
}

// handOver writes body to the file that the caller named.
func handOver(c *service.Request, body []byte) *service.Failure {
	if c.Artifact == nil {
		return fail("device-failed", "the file cannot be delivered to this caller")
	}
	file, err := temp(body)
	if err != nil {
		return fail("device-failed", err.Error())
	}
	defer func() { _ = file.Close() }()
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		return fail("device-failed", err.Error())
	}
	if err = c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: int64(len(body)), Mode: 0o600}, file); err != nil {
		return fail("device-failed", err.Error())
	}
	return nil
}

// testSaveHuman is the flow itself, or what its file has and wants.
func testSaveHuman(reply *object) string {
	var flow, out, next string
	var steps, checks int
	var needs, notes []string
	for key, into := range map[string]any{"flow": &flow, "out": &out, "steps": &steps, "checks": &checks, "needs": &needs, "notes": &notes, "next": &next} {
		_ = json.Unmarshal(reply.values[key], into)
	}
	if flow != "" {
		for _, note := range notes {
			flow += "# note: " + note + "\n"
		}
		return strings.TrimRight(flow, "\n")
	}
	lines := []string{fmt.Sprintf("✓ Saved %d step%s to %s", steps, plural(steps), out)}
	if checks != 0 {
		lines[0] += fmt.Sprintf(", with %d check%s", checks, plural(checks))
	}
	for _, name := range needs {
		lines = append(lines, "  it asks for "+name+": --env "+name+"=…, or --env-file for a secret")
	}
	for _, note := range notes {
		lines = append(lines, "  note: "+note)
	}
	if next != "" {
		lines = append(lines, "  next: "+next)
	}
	return strings.Join(lines, "\n")
}
