package main

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"

	"frostline/api/https"
	"frostline/cli/remote"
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

// routeUpdate is `frostline update` on a laptop: it replaces this front with the build the context's box pins, verified
// against the box's pinned key and the digests in its manifest. A box (where the kit's updater exists) keeps its own verb.
func (app *frontend) routeUpdate(ctx context.Context, tokens []string, contextName string, jsonMode bool) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "update" {
		return 0, false
	}
	if app.updater != "" {
		if _, err := os.Stat(app.updater); err == nil {
			return 0, false
		}
	}
	fail := func(kind render.ClientErrorKind, message, next string) (int, bool) {
		return writeCommandError(app.stdout, app.stderr, "update", jsonMode, kind, message, next, 2), true
	}
	if !app.contextsAllowed() {
		return fail(render.ClientPermission, contextsRefused, "run frostline from your own account")
	}
	rollback := len(tokens) == 2 && tokens[1] == "--rollback"
	if len(tokens) > 1 && !rollback {
		return fail(render.ClientUsage, "usage: "+updateUsage, updateUsage)
	}
	exe, err := app.exePath()
	if err != nil {
		return fail(render.ClientUsage, err.Error(), updateUsage)
	}
	if rollback {
		res, rerr := remote.Rollback(exe)
		if rerr != nil {
			return fail(render.ClientUsage, rerr.Error(), updateUsage)
		}
		pinned := app.pinOrigin()
		code := app.printUpdate(jsonMode, "rollback", &res)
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
	return app.printUpdate(jsonMode, "update", &res), true
}

// originOf opens the store and reads the origin of this front.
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

// pinOrigin keeps this front from updating itself after a rollback; it reports whether there was an origin to pin.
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
		err = fmt.Errorf("%w: no context to update from: run frostline login INVITE first", remote.ErrContext)
	}
	return rc, chosen, err
}

func (app *frontend) runUpdate(ctx context.Context, rc *remote.Resolved, exe string, opt remote.UpdateOptions) (remote.Updated, error) {
	build, err := app.build()
	if err != nil {
		return remote.Updated{}, err
	}
	opt.Smoke = app.updateSmoke
	return remote.Update(ctx, rc, build, exe, opt)
}

func (app *frontend) printUpdate(jsonMode bool, verb string, res *remote.Updated) int {
	human := fmt.Sprintf("frostline is already the box's build (%s)", remote.ShortDigest(res.To))
	if res.Changed {
		human = fmt.Sprintf("frostline %s: %s -> %s (the previous build is kept; `frostline update --rollback` restores it)", verb, remote.ShortDigest(res.From), remote.ShortDigest(res.To))
	}
	return app.printResult(jsonMode, struct {
		Command string `json:"cmd"`
		Path    string `json:"path"`
		From    string `json:"from"`
		To      string `json:"to"`
		Changed bool   `json:"changed"`
		OK      bool   `json:"ok"`
	}{verb, res.Path, res.From.String(), res.To.String(), res.Changed, true}, human)
}

// selfUpdateOff is the environment switch that keeps a front from updating itself on a client_update refusal.
const selfUpdateOff = "FROSTLINE_NO_SELF_UPDATE"

// autoUpdate answers a client_update refusal by updating and running the same command again, once. It acts only for the box
// this front came from, and not after a rollback: every context runs this one front, so another box that answers "update
// required" must not replace it (REVIEW-1690 B1, S2). The box refuses a stale client before it reads a call frame, so nothing
// ran and running again is safe; a command that already consumed stdin is never re-run (the caller passes only commands that
// did not). The re-run carries FROSTLINE_UPDATED, so a box whose build still does not match after an update fails with the
// ordinary message instead of looping. ok is false when no update was attempted or it failed (the refusal still follows).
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
