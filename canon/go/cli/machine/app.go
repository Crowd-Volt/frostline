package machine

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/cli/callerio"
	"frostline/codemode"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
)

// The app tool adds a simulator build from the machine the agent runs on: app({action: "add", path, name?}) runs this front's
// own `frostline app add RESOLVED --json`, the upload a person runs. It reads files of the person's and sends them to a box, so
// the call is held to the folders the person opened to the agent (codemode.Folders, the rule execute({file}) reads check files
// by too) and to a build a simulator runs (a .app folder, a .zip or a .tar.gz). The session checks the path to word its
// refusal; the upload, handed the session's folders (codemode.FoldersEnv), checks it again and checks the whole build on
// what it sends (callerio add_check.go), so nothing outside it can travel with it. The box then enforces the token's install
// scope and its own install checks.

const (
	maxAdds    = 4                // adds one session may run; more are the person's, from the terminal
	addTimeout = 15 * time.Minute // a whole build travels, and the box warms it
)

// addArgv checks an app tool call and builds the front's command line for it (after the context word): the arguments, the
// name, then the path.
func addArgv(folders *codemode.Folders, args map[string]any) ([]string, *Refusal) {
	if action, _ := args["action"].(string); action != "add" {
		return nil, refuse(arguments(), `app action is add`)
	}
	for key := range args {
		if key != "action" && key != "path" && key != "name" {
			return nil, refuse(arguments(), "app add takes only path and name, not %q", clip(key, 64))
		}
	}
	given, present, r := text(args, "path")
	if r != nil {
		return nil, r
	}
	if !present || given == "" || strings.ContainsRune(given, 0) || len(given) > 4096 {
		return nil, refuse(arguments(), "path is the build to add: a .app folder, a .zip or a .tar.gz, relative to the agent's working folder or absolute")
	}
	name, named, r := text(args, "name")
	if r != nil {
		return nil, r
	}
	if named {
		if problem := lifecycle.AppNameError(name); problem != "" {
			return nil, refuse(nextstep.Help("app add"), "name: %s", problem)
		}
	}
	resolved, _, _, refusal := callerio.AgentBuild(folders, given)
	if refusal != nil {
		return nil, &Refusal{Message: "app add refused: " + refusal.Message, Next: refusal.Step}
	}
	argv := []string{"app", "add", resolved}
	if named {
		argv = append(argv, "--name", name)
	}
	return append(argv, "--json"), nil
}

// callApp runs one app tool call. It needs no device: it runs before the box has named the session's one. Code Mode off is not
// gated here: the switch is read only on the box, by `frostline run`.
func (r *Runner) callApp(ctx context.Context, args map[string]any) *codemode.Record {
	capped := func() *codemode.Record {
		return failure("usage", fmt.Sprintf("this session has added %d builds, the most one agent session may; add more from your terminal", maxAdds),
			nextstep.Words("app add in your terminal takes as many builds as you give it"))
	}
	r.mu.Lock()
	full := r.adds >= maxAdds
	r.mu.Unlock()
	if full {
		return capped()
	}
	argv, refusal := addArgv(r.folders, args)
	if refusal != nil {
		return failure("usage", refusal.Message, refusal.Next)
	}
	r.mu.Lock()
	if r.ending {
		r.mu.Unlock()
		return failure("cli", "this session has ended; app ran nothing", nextstep.Step{})
	}
	if r.adds >= maxAdds {
		r.mu.Unlock()
		return capped()
	}
	r.adds++
	r.calls.Add(1)
	life := r.lifeLocked()
	r.mu.Unlock()
	defer r.calls.Done()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	defer context.AfterFunc(life, cancel)() //nolint:contextcheck // the session's own lifetime, as Call
	return addReply(r.run(ctx, "", argv))
}

// addReplyFields are what an add's answer keeps (service/verbs/lifecycle/add.go row and kept): the app, and whether the build
// was kept as it is (unchanged) or older copies replaced; starts and why when its first launch failed. The registry path and everything else stay out.
var addReplyFields = []string{"ok", "starts", "why", "name", "display", "bundle_id", "version", "unchanged", "older_copies"}

// addReply is the agent's view of what the front answered: a small whitelist on success with the launch in words (it is a call of a script,
// and the command for it would start the app on the person's own device), and on failure
// the box's or the upload's own refusal.
func addReply(answer *codemode.Record) *codemode.Record {
	out := codemode.NewObject()
	if !answer.IsTrue("ok") {
		out.SetBool("ok", false)
		for _, key := range []string{"error", "message", "next", "hint", "or"} {
			if answer.Has(key) {
				out.SetRecord(key, answer.Get(key))
			}
		}
		return out
	}
	for _, key := range addReplyFields {
		if answer.Has(key) {
			out.SetRecord(key, answer.Get(key))
		}
	}
	if name := answer.Text("name"); name != "" && !answer.Has("starts") { // one that does not start says why instead
		quoted, _ := json.Marshal(name)
		up := "d.up(" + string(quoted) + ")"
		sayNext(out, nextstep.Words(up+" in a script starts it; a device that is up keeps the build it runs until d.down(); "+up))
	}
	return out
}
