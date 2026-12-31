//go:build linux

package run

import (
	"context"
	"path/filepath"
	"strconv"

	"frostline/codemode/runjson"
	"frostline/domain/nextstep"
)

// ProjectCall is one d.up({project: DIR}): the folder as the script gave it, the phone ("" for the caller's own) and the words after
// `rn up` that the script chose, and what its environment says beside the caller's (begins). Its answer is the command's own, or a refusal.
type ProjectCall func(ctx context.Context, device, folder string, words, env []string) runjson.Object

// projectElsewhere is what a run reads whose caller may open no project of this machine: it came with a login's token, through a
// forced command, or from another run.
const projectElsewhere = "d.up({project}) opens a project of the machine that has the phones: for an agent or a shell of its own account there, outside fl.each"

// openProject makes d.up({project: DIR}) the step's call. The command is not the run's inner call: `frostline rn` takes none from a script,
// so whoever started the run says how a project is opened for it (BrokerOptions.Project), and for whom not at all.
func (b *Broker) openProject(s *step, args map[string]any) map[string]any {
	if b.opts.Project == nil || b.scoped {
		return b.reject(s.c, "up", s.seq, s.t0, projectElsewhere, "permission", boolp(false), false,
			way(map[string]any{}, nextstep.Words("through a login, the rn tool opens the project of your own machine")))
	}
	folder, _ := args["project"].(string)
	var words []string
	if app := runjson.Text(args["app"]); app != "" {
		if app[0] == '-' {
			return b.reject(s.c, "up", s.seq, s.t0, "app is the name of an added app", "usage", boolp(false), false, nil)
		}
		words = append(words, app)
	}
	for _, name := range []string{"port", "minutes"} {
		if n, isInt := runjson.Int(args[name]); isInt {
			words = append(words, "--"+name, strconv.FormatInt(n, 10))
		}
	}
	s.op, s.args, s.target, s.kind = "up", args, filepath.Base(folder), "project"
	s.open = func(ctx context.Context) any {
		if !b.opts.Deadline.IsZero() {
			bounded, cancel := context.WithDeadline(ctx, b.opts.Deadline)
			defer cancel()
			ctx = bounded
		}
		said := b.begins("up", b.deviceOf(s.c))
		answer := b.opts.Project(ctx, b.deviceOf(s.c), folder, words, said)
		b.began(said, b.deviceOf(s.c), map[string]any(answer))
		if b.opts.Deadline.IsZero() || ctx.Err() == nil {
			b.opened(b.deviceOf(s.c), answer)
			return projectReply(answer)
		}
		return map[string]any{"ok": false, "cmd": "rn", "error": "timeout", "message": "the project was not open at the end of the run's " + timeoutAdviceS(b.opts.Timeout)}
	}
	return nil
}

// projectReply is what a script reads of `rn up`: the phone, the app's state and the Metro behind it, or why there is none; and the
// JavaScript error of an app that died of one at its start, for that is "ready" all the same.
func projectReply(answer runjson.Object) map[string]any {
	out := map[string]any{"ok": runjson.Truthy(answer["ok"]), "cmd": "rn"}
	copyKeys(out, answer, append(wayKeys(), "error", "message", "device", "already", "session", "state", "warning", "js_error", "unsure_js_error", "metro_url", "metro_log")...)
	return out
}
