package main

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"frostline/api/https"
	"frostline/cli/frontdocs"
	"frostline/cli/remote"
	"frostline/domain/nextstep"
	"frostline/render"
)

const updateUsage = "frostline [--context NAME] update [--rollback]"

// exePath is the real file of the running front (symlinks resolved): the file an update replaces.
func (app *frontend) exePath() (string, error) {
	exe, err := filepath.EvalSymlinks(app.self())
	if err != nil {
		return "", fmt.Errorf("find the running frostline: %w", err)
	}
	return exe, nil
}

// routeUpdate is `frostline update` on a laptop: it replaces this front with the build the context's box pins, checked
// against the box's pinned key and its manifest's digests. A box (with the kit's updater) keeps its own verb unless the call
// names a context (--context, FROSTLINE_CONTEXT) or one is saved and current: then it follows that box, as every verb does
// through a context.
func (app *frontend) routeUpdate(ctx context.Context, tokens []string, contextName string, jsonMode bool) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "update" {
		return 0, false
	}
	fail := func(kind render.ClientErrorKind, message string, next nextstep.Step) (int, bool) {
		return app.refuse("update", jsonMode, kind, message, next, 2), true
	}
	if restrictedOrigin(app.originLookup) {
		return fail(render.ClientPermission, "an update needs a direct shell as your Unix account", nextstep.Words("run update from your own shell"))
	}
	if app.updater != "" {
		if _, err := os.Stat(app.updater); err == nil && !app.contextChosen(contextName) {
			return 0, false
		}
	}
	if frontdocs.HelpRequested(tokens[1:]) {
		_, _ = fmt.Fprint(app.stdout, frontdocs.UpdatePage.Render(0, false))
		return 0, true
	}
	if !app.contextsAllowed() {
		return fail(render.ClientPermission, contextsRefused, nextstep.Words("run Frostline from your own account"))
	}
	rollback := len(tokens) == 2 && tokens[1] == "--rollback"
	if len(tokens) > 1 && !rollback {
		return fail(render.ClientUsage, "usage: "+updateUsage, nextstep.Help("update"))
	}
	exe, err := app.exePath()
	if err != nil {
		return fail(render.ClientUsage, err.Error(), nextstep.Help("update"))
	}
	if rollback {
		res, rerr := remote.Rollback(exe)
		if rerr != nil {
			return fail(render.ClientUsage, rerr.Error(), nextstep.Help("update"))
		}
		pinned := app.pinOrigin()
		code := app.printUpdate(jsonMode, "rollback", "", &res)
		if pinned && !jsonMode {
			_, _ = fmt.Fprintln(app.stdout, "frostline will not update itself again until you run `frostline update`")
		}
		return code, true
	}
	rc, _, err := app.updateContext(contextName)
	if err != nil {
		return app.remoteFailure("update", jsonMode, err), true
	}
	store, origin, haveOrigin, err := app.originOf()
	if err != nil {
		return app.remoteFailure("update", jsonMode, err), true
	}
	defer store.Close()
	opt := remote.UpdateOptions{}
	if haveOrigin && origin.Core == rc.Core {
		opt.MinSeq = origin.Seq
	}
	res, err := app.runUpdate(ctx, &rc, exe, opt)
	if err != nil {
		return app.remoteFailure("update", jsonMode, err), true
	}
	if !store.Empty() {
		if serr := store.SetOrigin(&remote.Origin{Core: rc.Core, Context: rc.Name, Seq: res.Seq}); serr != nil {
			return app.remoteFailure("update", jsonMode, serr), true
		}
		if haveOrigin && origin.Core != rc.Core && !jsonMode {
			_, _ = fmt.Fprintf(app.stdout, "frostline now follows box %s (it was %s): every context runs this front\n", rc.Name, origin.Context)
		}
	}
	return app.printUpdate(jsonMode, "update", rc.Name, &res), true
}

// originOf opens the store and reads this front's origin.
func (app *frontend) originOf() (*remote.Store, remote.Origin, bool, error) {
	store, err := app.openStore(false)
	if err != nil {
		return nil, remote.Origin{}, false, err
	}
	o, ok, err := store.Origin()
	if err != nil {
		store.Close()
		return nil, remote.Origin{}, false, err
	}
	return store, o, ok, nil
}

// pinOrigin keeps this front from updating itself after a rollback; it reports whether there was one.
func (app *frontend) pinOrigin() bool {
	store, origin, ok, err := app.originOf()
	if err != nil {
		return false
	}
	defer store.Close()
	if !ok {
		return false
	}
	origin.Pinned = true
	return store.SetOrigin(&origin) == nil
}

// contextChosen reports whether a call runs through a context: one named by --context or FROSTLINE_CONTEXT, else the saved
// current one (never for what serve runs on the box, and never as root).
func (app *frontend) contextChosen(name string) bool {
	if !app.contextsAllowed() {
		return false
	}
	if name != "" || app.getenv("FROSTLINE_CONTEXT") != "" {
		return true
	}
	if app.underServe() {
		return false
	}
	store, err := app.openStore(false)
	if err != nil {
		return false
	}
	defer store.Close()
	current, err := store.Current()
	return err == nil && current != ""
}

func (app *frontend) updateContext(name string) (remote.Resolved, bool, error) {
	if name == "" {
		name = app.getenv("FROSTLINE_CONTEXT")
	}
	store, err := app.openStore(false)
	if err != nil {
		return remote.Resolved{}, false, err
	}
	defer store.Close()
	rc, chosen, err := store.Resolve(name)
	if err == nil && !chosen {
		err = fmt.Errorf("%w: no context to update from: run your install line first", remote.ErrContext)
		if all, _, lerr := store.List(); lerr == nil && len(all) > 0 {
			names := make([]string, 0, len(all))
			for i := range all {
				names = append(names, all[i].Name)
			}
			err = fmt.Errorf("%w: no context is current: name the box to update from, frostline update --context NAME (%s)", remote.ErrContext, strings.Join(names, ", "))
		}
	}
	return rc, chosen, err
}

func (app *frontend) runUpdate(ctx context.Context, rc *remote.Resolved, exe string, opt remote.UpdateOptions) (remote.Updated, error) {
	build, err := app.build()
	if err != nil {
		return remote.Updated{}, err
	}
	opt.Smoke, opt.Getenv = app.updateSmoke, app.getenv
	return remote.Update(ctx, rc, build, exe, opt)
}

// printUpdate reports an update or a rollback; box names the context's box an update came from ("" for a rollback).
func (app *frontend) printUpdate(jsonMode bool, verb, box string, res *remote.Updated) int {
	human := fmt.Sprintf("frostline is already the box's build (%s)", remote.ShortDigest(res.To))
	from := ""
	if box != "" {
		human = fmt.Sprintf("frostline is already box %s's build (%s)", box, remote.ShortDigest(res.To))
		from = " from box " + box
	}
	if res.Changed {
		human = fmt.Sprintf("frostline %s%s: %s -> %s (the previous build is kept; `frostline update --rollback` restores it)", verb, from, remote.ShortDigest(res.From), remote.ShortDigest(res.To))
	}
	return app.printResult(jsonMode, struct {
		Command string `json:"cmd"`
		Box     string `json:"box,omitempty"`
		Path    string `json:"path"`
		From    string `json:"from"`
		To      string `json:"to"`
		frontdocs.SkillReport
		Changed bool `json:"changed"`
		OK      bool `json:"ok"`
	}{verb, box, res.Path, res.From.String(), res.To.String(), res.Skills, res.Changed, true}, human+res.Skills.Human())
}

// selfUpdateOff keeps a front from updating itself on a client_update refusal.
const selfUpdateOff = "FROSTLINE_NO_SELF_UPDATE"

// autoUpdate answers a client_update refusal by updating and running the same command again, once. It acts only for the box
// this front came from, and not after a rollback: every context runs this one front, so another box that answers "update
// required" must not replace it (REVIEW-1690 B1, S2). The box refuses a stale client before it reads a call frame, so nothing
// ran and running again is safe; the caller never passes a command that already consumed stdin. The re-run carries
// FROSTLINE_UPDATED, so a box whose build still does not match after an update fails with the ordinary message instead of
// looping. ok is false when no update ran or it failed (the refusal still follows).
func (app *frontend) autoUpdate(ctx context.Context, rc *remote.Resolved, stale *https.UpdateRequired, raw []string) (code int, ok bool) {
	if app.getenv("FROSTLINE_UPDATED") != "" || app.getenv(selfUpdateOff) != "" || !app.contextsAllowed() {
		return 0, false
	}
	store, origin, have, err := app.originOf()
	if err != nil {
		return 0, false
	}
	defer store.Close()
	exe, err := app.exePath()
	if err != nil {
		return 0, false
	}
	opt := remote.UpdateOptions{Want: stale.Want, Auto: true}
	if have {
		opt.Origin, opt.MinSeq = &origin, origin.Seq
	}
	res, err := app.runUpdate(ctx, rc, exe, opt)
	if err != nil {
		switch {
		case errors.Is(err, remote.ErrOrigin) && have && origin.Pinned:
			_, _ = fmt.Fprintln(app.stderr, "frostline: self-update is off after a rollback; run `frostline update` to move to the box's build")
		case errors.Is(err, remote.ErrOrigin):
			from := "an earlier install"
			if have {
				from = "box " + origin.Context
			}
			_, _ = fmt.Fprintf(app.stderr, "frostline: this front is %s's build; box %s runs a different one: `frostline update --context %s` makes it the front for every context\n", from, rc.Name, rc.Name)
		case !errors.Is(err, fs.ErrPermission): // a front the user cannot write (root's) is the ordinary case, not news
			_, _ = fmt.Fprintf(app.stderr, "frostline: could not update itself: %v\n", err)
		}
		return 0, false
	}
	if !res.Changed {
		return 0, false
	}
	origin.Seq = res.Seq
	_ = store.SetOrigin(&origin)
	_, _ = fmt.Fprintf(app.stderr, "frostline: updated to the box's build %s; running your command again\n", remote.ShortDigest(res.To))
	return app.exec(exe, raw, replaceEnv(os.Environ(), "FROSTLINE_UPDATED", "1")), true
}
