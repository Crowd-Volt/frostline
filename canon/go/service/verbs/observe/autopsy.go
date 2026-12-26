package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"path"
	"path/filepath"
	"strings"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// serveAutopsy serves `frostline autopsy`: what killed a retained run, read-only. The core resolves the run and checks the caller's
// right to read it (the logs verb's way to a run: the same grants, the same "last"); the kit's analysis then reads the run's folder
// and answers one bounded, redacted object.
func (v *Verbs) serveAutopsy(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "autopsy")
	args, ok := service.TypedArguments(c.Args).(*schema.AutopsyArgs)
	if !ok {
		return r.failed(fail("usage", "invalid autopsy arguments")), nil
	}
	if v.Autopsy == nil {
		return r.failed(fail("device-failed", "this box has no autopsy tool")), nil
	}
	l := v.runCall(c, r)
	reply, human, f := l.autopsy(ctx, v.Autopsy, deref(args.Run))
	if f != nil {
		return r.failed(f), nil
	}
	if human != nil {
		r.lines = human
	}
	reply.before("verdict", "run") // a reader that cuts the answer has what killed the run
	if deref(args.Run) == "" {
		v.withThreads(ctx, c, l, reply) // a live device's autopsy carries what `snapshot` captured: its threads
	}
	return r.finish(reply), nil
}

// threadsWindow is how long the thread capture of a running session waits for the snapshotter, seconds.
const threadsWindow = 20.0

// withThreads adds the threads of the device's running session to an autopsy of its own run: the capture the bare `snapshot` verb
// made, now part of what autopsy says about a live device. A device that is not running, a runtime that cannot be asked and a
// snapshotter that does not answer leave the autopsy as it is; the last two say so under threads_error.
func (v *Verbs) withThreads(ctx context.Context, c *service.Request, l *logsCall, reply *object) {
	if v.Threads == nil {
		return
	}
	rec, alive, f := l.currentSession(ctx)
	if f != nil || rec == nil || !alive || rec.State == "ended" || rec.State == "failed" {
		return
	}
	doc, err := v.Threads.Threads(ctx, ports.RunAs{Device: string(c.Device), Env: c.Env, RunOwnerOnly: c.RunOwnerOnly}, threadsWindow)
	if err != nil {
		reply.set("threads_error", "the device's threads could not be captured")
		return
	}
	threads := map[string]json.RawMessage{}
	for k, raw := range doc {
		if k != "cmd" && k != "ms" && k != "ok" {
			threads[k] = raw
		}
	}
	reply.set("threads", threads)
}

func (l *logsCall) autopsy(ctx context.Context, engine ports.AutopsyEngine, name string) (*object, []string, *service.Failure) {
	run, saved, f := l.runArg(ctx, name)
	if f != nil {
		return nil, nil, f.WithStep(nextstep.Frostline("run", "list"))
	}
	req, f := l.autopsyRequest(ctx, run, saved, name == "")
	if f != nil {
		return nil, nil, f
	}
	defer closeAppLog(req)
	req.Human = l.c.Reply == wire.ReplyText && l.c.Output == wire.OutputHuman
	if err := l.c.Commit(); err != nil {
		return nil, nil, fail("permission", "autopsy authorization changed")
	}
	return l.analysis(ctx, engine, req)
}

// autopsyRequest is the question to the engine about a run the core has resolved and checked: what `autopsy` and the crash section of
// `report` both ask, so both answer from one analysis. unnamed says the caller named no run: the device's own run then also names the
// forwards that went down.
//
// saved is the run's session record as runArg found it. For a run that is not the device's live session it names the app-run folder
// of the run's recorded launch and its device: the app's log there is pinned through the guest door, as `logs --native --run` pins it
// under the same grant, for the engine to read, and the answer names the run's own device instead of the caller's.
func (l *logsCall) autopsyRequest(ctx context.Context, run string, saved *record, unnamed bool) (*ports.AutopsyRequest, *service.Failure) {
	current, _, f := l.currentSession(ctx)
	if f != nil {
		return nil, f
	}
	state := l.Logs.StateDir()
	req := &ports.AutopsyRequest{RunDir: path.Join(l.runsDir(), run), State: state, Runs: l.runsDir(), Device: l.device, Secrets: l.Logs.Secrets()}
	if current != nil && path.Base(current.Run) == run {
		// only the device's own run is its session's: another run, the caller's newest under "last" when the device's is not theirs,
		// is read without that session's evidence or forwards
		req.Active = current.raw
		if unnamed {
			req.ForwardDir = l.forwardDir(state)
		}
	} else if saved != nil && path.Base(path.Clean(saved.Run)) == run {
		if !saved.AppRun.IsZero() {
			if log, err := l.Logs.Open(ctx, saved.AppRun, "stderr.log"); err == nil {
				req.AppLog = log
			}
		}
		if saved.Device != "" {
			req.Device = saved.Device
		}
	}
	if doc, found, err := l.Logs.RunDoc(ctx, run, ports.RunSession); err == nil && found {
		req.Saved = doc
	}
	return req, nil
}

// closeAppLog closes the app log autopsyRequest pinned, once the engine has read it.
func closeAppLog(req *ports.AutopsyRequest) {
	if req.AppLog != nil {
		_ = req.AppLog.Close()
	}
}

// ask puts the question to the engine: its answer, or the failure a refusal, an error or a missing tool is.
func (l *logsCall) ask(ctx context.Context, engine ports.AutopsyEngine, req *ports.AutopsyRequest) (ports.AutopsyAnswer, *service.Failure) {
	got, err := engine.Analyze(ctx, req)
	if err != nil {
		return ports.AutopsyAnswer{}, fail("device-failed", "the autopsy could not be read: "+firstLine(err.Error())).WithStep(nextstep.Frostline("doctor"))
	}
	switch got.Error {
	case "":
	case "permission", "not-found":
		return ports.AutopsyAnswer{}, fail(got.Error, got.Message).WithStep(nextstep.Frostline("run", "list"))
	default:
		return ports.AutopsyAnswer{}, fail("device-failed", "the autopsy tool refused: "+got.Error).WithStep(nextstep.Frostline("doctor"))
	}
	return got, nil
}

// analysis asks the engine and reads its answer as an ordered object.
func (l *logsCall) analysis(ctx context.Context, engine ports.AutopsyEngine, req *ports.AutopsyRequest) (*object, []string, *service.Failure) {
	got, f := l.ask(ctx, engine, req)
	if f != nil {
		return nil, nil, f
	}
	reply, err := orderedObject(got.Result)
	if err != nil {
		return nil, nil, fail("device-failed", "the autopsy tool answered something unreadable").WithStep(nextstep.Frostline("doctor"))
	}
	return reply, got.Human, nil
}

// forwardDir is the folder of the device's live forwards: the solo session's is beside its session record, a named device's under
// devices.
func (l *logsCall) forwardDir(state string) string {
	agent := filepath.Join(state, "frostline-agent")
	if l.device == "solo" {
		return filepath.Join(agent, "forward")
	}
	return filepath.Join(agent, "devices", l.device, "forward")
}

func firstLine(s string) string {
	line, _, _ := strings.Cut(strings.TrimSpace(s), "\n")
	return line
}

// orderedObject reads a JSON object, keeping its keys in the order they were written.
func orderedObject(raw []byte) (*object, error) {
	dec := json.NewDecoder(bytes.NewReader(raw))
	if tok, err := dec.Token(); err != nil || tok != json.Delim('{') {
		return nil, errors.New("not an object")
	}
	out := newObject()
	for dec.More() {
		key, err := dec.Token()
		if err != nil {
			return nil, err //nolint:wrapcheck // the decoder's own message
		}
		var value json.RawMessage
		if err := dec.Decode(&value); err != nil {
			return nil, err //nolint:wrapcheck // the decoder's own message
		}
		name, _ := key.(string)
		out.set(name, value)
	}
	return out, nil
}
