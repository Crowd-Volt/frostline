package rn

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
)

// `rn reload`: the app fetches its JavaScript anew. With --expect it is proved: a new bundle that Metro served, the label on the screen, and
// the screen standing still. It looks at the phone while it waits, because the app may not be there to take a reload: Expo Go lays a page of
// its own over an app that failed at its start, and only that page's button opens the project again.
//
// In an agent's shell a reload that brings nothing is over as soon as the screen says so. Outside one it waits as long as it did in 0.2.0,
// whatever the screen does (Env.patient): 120 s for the bundle, 15 s when the label was there before, and for the label what is left of them.

func (e *Env) runReload(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, []string{"--expect", "--settle"}, nil)
	if err != nil || len(flags.words) > 0 {
		return 0, errors.Join(ErrUsage, err)
	}
	expect, hasExpect := flags.one("--expect")
	settle, hasSettle := flags.one("--settle")
	if !hasExpect && !hasSettle {
		return e.plainReload(ctx), nil
	}
	wait := reloadSettle
	if hasSettle {
		seconds, perr := strconv.ParseFloat(settle, 64)
		if perr != nil || seconds < 0 {
			return 0, fmt.Errorf("%w: --settle takes seconds", ErrUsage)
		}
		wait = time.Duration(seconds * float64(time.Second))
	}
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	result, err := e.reloadWithProof(ctx, dir, expect, wait, reloadLimit)
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	printJSON(e.IO.Stdout, result)
	return reloadExit(result), nil
}

// plainReload sends the reload and answers at once.
func (e *Env) plainReload(ctx context.Context) int {
	if dir, err := e.stateDirectory(); err == nil {
		if live, lerr := e.liveSession(ctx, dir); lerr == nil && ok(live) && isExpoGo(live) && e.tapTryAgain(ctx) {
			printJSON(e.IO.Stdout, map[string]any{"ok": true, "tapped": expoTryAgain, "message": tappedSentence})
			return 0
		}
	}
	return e.runControl(ctx, "reload")
}

// reloadExit is rn reload --expect's exit code: exitFor's, and exitNotReloaded for a reload that fetched nothing while the label
// was on screen before and after.
func reloadExit(result map[string]any) int {
	if text(result, "error") == notReloaded {
		return exitNotReloaded
	}
	return exitFor(result)
}

const (
	// reloadLimit is the longest a reload waits for a bundle that is on its way: Metro may have all of it to build again.
	reloadLimit = 120 * time.Second
	// reloadControlWait bounds the control 'reload' call: the front's POST /reload (10 s answer) and then its message-socket
	// fallback (3 s answer), each after its own dial.
	reloadControlWait = 45 * time.Second
	// reloadLabelLeast is what a patient wait for the label has at the least, however long the bundle took.
	reloadLabelLeast = 5 * time.Second
	// notReloaded is the error of a reload --expect that fetched no new bundle while the label was on screen before and after;
	// rn reload exits exitNotReloaded for it.
	notReloaded     = "not-reloaded"
	exitNotReloaded = 3

	tappedSentence = "Expo Go's error page lay over the app; its \"" + expoTryAgain + "\" was tapped, which opens the project again"
)

// Variables so a test can lower them.
var (
	reloadLook  = 3 * time.Second        // how long a wait for a new bundle goes on before the phone is looked at
	reloadQuiet = 5 * time.Second        // from here without a request the screen has to be moving
	reloadStill = 400 * time.Millisecond // how long the screen stands still before a reload is over
	reloadCalm  = 4 * time.Second        // for an app that never does
	// reloadOnScreenWait is how long a patient reload waits for a new bundle when the --expect label was on screen before it.
	reloadOnScreenWait = 15 * time.Second
)

// reloading is one reload with its proof.
type reloading struct {
	until  time.Time      // the end of a patient reload
	over   map[string]any // what the box says of an app that has ended before it asked for its new JavaScript
	e      *Env
	dir    string
	t0     float64       // Unix seconds: a bundle request from here on is this reload's
	fatal  float64       // errors up to here in the app's log are old
	least  time.Duration // how long a bundle is waited for whatever the screen does: 0 in an agent's shell
	expo   bool          // the app is Expo Go, whose error page is known
	tapped bool          // "Try again" on that page
}

// reloadWithProof reloads through the front and proves it: a fresh bundle request after the reload, its successful response,
// then the expected label on screen (when one is given).
func (e *Env) reloadWithProof(ctx context.Context, dir, expect string, settle, timeout time.Duration) (map[string]any, error) {
	lastFile := filepath.Join(dir, "last-reload")
	var last float64
	if data, err := readPrivateText(lastFile); err == nil {
		last, _ = strconv.ParseFloat(strings.TrimSpace(data), 64)
	}
	waited := max(0, settle-time.Duration((unixNow()-last)*float64(time.Second)))
	select {
	case <-time.After(waited):
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	live, err := e.liveSession(ctx, dir)
	if err != nil {
		return nil, err
	}
	r := &reloading{e: e, dir: dir, expo: isExpoGo(live), fatal: e.lastFatal(ctx)}
	// An edit that Fast Refresh already applied puts the label on screen before any reload, and some apps fetch no new bundle
	// after one (MEASURED 2026-12-19, an flb-built Expo SDK 58 debug build: 2 reloads sent, no fetch in 120 s). A label on screen
	// does not prove the edit (it may predate it), so no fetch is still a failure, with its own exit code.
	onScreen := expect != "" && e.labelOnScreen(ctx, expect, 0)
	r.t0, r.until = unixNow(), time.Now().Add(timeout)
	switch {
	case !e.patient(0):
	case onScreen:
		r.least = min(timeout, reloadOnScreenWait)
	default:
		r.least = timeout
	}
	began, sentTo := r.t0, any(nil)
	if !r.tryAgain(ctx) {
		sent, serr := e.controlWithin(ctx, dir, "reload", reloadControlWait)
		if serr != nil {
			return nil, serr
		}
		sentTo = sent["reload_sent"]
		if !ok(sent) {
			return r.notConnected(ctx, sent), nil
		}
	}
	out := map[string]any{"reload_sent": sentTo, "settle_wait_s": round(waited.Seconds(), 1)}
	if waited >= time.Second {
		out["waited"] = fmt.Sprintf("%d s, as another reload had just happened: a second one right after it can end the app (--settle SECONDS changes that)",
			int(waited.Round(time.Second)/time.Second))
	}
	for {
		status, serr := r.bundle(ctx, timeout)
		if serr != nil {
			return nil, serr
		}
		if r.over != nil {
			maps.Copy(out, appEnded(r.over, "its new JavaScript"))
			return out, nil
		}
		if status == nil {
			if werr := r.remember(lastFile, onScreen && e.labelOnScreen(ctx, expect, 5)); werr != nil {
				return nil, werr
			}
			return r.nothingFetched(ctx, out, expect, onScreen, unixNow()-began), nil
		}
		app, _ := status["app"].(map[string]any)
		bundle, _ := app["bundle"].(map[string]any)
		started, _ := bundle["started"].(float64)
		seconds, _ := bundle["seconds"].(float64)
		out["reloaded"], out["bundle"], out["bundle_request_s"] = true, text(bundle, "state"), round(started-began, 3)
		if state := text(bundle, "state"); state != "loaded" {
			reason := text(bundle, "error")
			if reason == "" {
				reason = state
			}
			out["ok"], out["error"], out["message"] = false, "bundle-failed", reason
			return out, nil
		}
		out["bundle_ok_s"] = round(started+seconds-began, 3)
		if r.tryAgain(ctx) { // the app fetched its new JavaScript under that page, which shows none of it
			continue
		}
		again, serr := r.shown(ctx, out, expect, began)
		if again {
			continue
		}
		if serr == nil && ok(out) {
			serr = r.remember(lastFile, true)
		}
		return out, serr
	}
}

// shown waits for what the reloaded app shows and writes it into out: the label, the screen standing still, or what is there instead. again
// says that Expo Go's error page came up and was tapped, so that the wait for a bundle begins anew.
func (r *reloading) shown(ctx context.Context, out map[string]any, expect string, began float64) (again bool, err error) {
	e := r.e
	place := e.askPlace(r.dir)
	out["ok"] = true
	if r.tapped {
		out["tapped"], out["message"] = expoTryAgain, tappedSentence
	}
	if expect != "" {
		ask := &labelAsk{label: expect, after: r.fatal, place: place, moving: func() bool { return e.bundleInFlight(ctx, r.dir, r.t0) }}
		if r.least > 0 {
			ask.most = max(reloadLabelLeast, time.Until(r.until))
		}
		seen := e.awaitLabel(ctx, ask)
		switch {
		case seen.broken != nil:
			r.broken(out, seen.broken)
			return false, nil
		case seen.gone:
			maps.Copy(out, appEnded(seen.box, strconv.Quote(expect)))
			return false, ctx.Err()
		case !seen.found && r.tryAgain(ctx):
			return true, nil
		case !seen.found:
			out["ok"], out["error"], out["message"] = false, "not-ready", "The app loaded its new JavaScript. "+seen.missing(expect)+seen.ended(labelWait, seen.near())
			out["labels"] = append([]string{}, seen.labels...)
			if seen.early {
				e.withNext(out, nil, waitOn(expect, 0).Hint(waitsOn))
			}
			return false, ctx.Err()
		}
		out["ready_s"] = round(unixNow()-began, 3)
	}
	out["still"] = e.standsStill(ctx, reloadStill, reloadCalm) // a page that fades in has its label long before it can be looked at
	if broken := e.errorOnScreen(ctx, r.fatal, place); broken != nil {
		r.broken(out, broken)
	}
	return false, ctx.Err()
}

// broken writes an error that the app shows into the reload's answer.
func (r *reloading) broken(out map[string]any, shown *appError) {
	maps.Copy(out, shown.answer(r.e.Device, nextstep.Frostline("rn", "reload")))
	r.e.settle(out, nil)
}

// remember keeps the time of a reload that reached the screen: the next one waits a moment after it (reloadSettle).
func (r *reloading) remember(file string, reached bool) error {
	if !reached {
		return nil
	}
	return writePrivateText(file, strconv.FormatFloat(unixNow(), 'f', 6, 64))
}

// bundle waits for the end of a bundle request of this reload, at most limit: nil when the app asked for none and its screen stands still, in a
// patient reload once its time is over, and when the app has ended (over).
func (r *reloading) bundle(ctx context.Context, limit time.Duration) (map[string]any, error) {
	e, began := r.e, time.Now()
	quiet := began // since when nothing was done that would make the app ask
	for {
		// The keeper answers when the app's bundle request after t0 has ended: it waits on the bundle record's own changes.
		status, err := e.awaitBundle(ctx, r.dir, r.t0, min(max(limit-time.Since(began), time.Millisecond), reloadLook))
		switch {
		case err != nil:
			return nil, err
		case ok(status):
			return status, nil
		case text(status, "error") == "usage": // a keeper that predates the wait verb
			return nil, errors.New("this RN session was started by an older frostline and cannot be waited on: frostline rn down, then frostline rn up")
		case text(status, "error") != "timeout":
			return nil, fmt.Errorf("the session refused the bundle wait: %s", text(status, "error"))
		}
		if r.over = e.appOver(ctx); r.over != nil || time.Since(began) >= limit {
			return nil, nil //nolint:nilnil // no bundle, and no error of this call
		}
		if e.bundleInFlight(ctx, r.dir, r.t0) { // SEC-3510 F2: a fetch that began after the reload is still running
			continue
		}
		if r.tryAgain(ctx) {
			quiet = time.Now()
			continue
		}
		if since := time.Since(began); since < r.least {
			continue
		} else if r.least > 0 {
			return nil, nil //nolint:nilnil // as above
		}
		if time.Since(quiet) >= reloadQuiet && e.standsStill(ctx, stillFor, 0) && !e.bundleInFlight(ctx, r.dir, r.t0) {
			if status, err = e.awaitBundle(ctx, r.dir, r.t0, time.Millisecond); err != nil || !ok(status) {
				return nil, err
			}
			return status, nil
		}
	}
}

// tryAgain taps the button of Expo Go's error page when that page is up, once in a reload.
func (r *reloading) tryAgain(ctx context.Context) bool {
	if r.tapped || !r.expo {
		return false
	}
	at := unixNow()
	if !r.e.tapTryAgain(ctx) {
		return false
	}
	r.tapped, r.t0 = true, at
	return true
}

// tapTryAgain taps the button of Expo Go's error page, when the phone shows that page.
func (e *Env) tapTryAgain(ctx context.Context) bool {
	if labels, err := e.labels(ctx); err != nil || !expoErrorPage(labels) {
		return false
	}
	tapped, err := e.CLI.JSON(ctx, []string{"tap", expoTryAgain}, 30*time.Second)
	return err == nil && ok(tapped)
}

// isExpoGo says whether the session with this status shows its project in Expo Go.
func isExpoGo(live map[string]any) bool {
	return text(live, "project") != "" || strings.HasPrefix(text(live, "rn_app"), expoGoPrefix)
}

// notConnected answers for an app that holds no connection a reload could be sent on.
func (r *reloading) notConnected(ctx context.Context, sent map[string]any) map[string]any {
	code := text(sent, "error")
	if code == "" {
		code = "not-ready"
	}
	out := map[string]any{"ok": false, "error": code, "reload_sent": sent["reload_sent"]}
	if broken := r.e.shownError(ctx, 0, r.e.askPlace(r.dir)); broken != nil {
		r.broken(out, broken)
		return out
	}
	out["message"] = "the app has no open connection to Metro, so the reload was not sent" + r.onScreen(ctx, out)
	return r.e.withNext(out, nil, nextstep.Frostline("look").
		Hint("is the app still running? A release build never connects to Metro: rn push puts this project's JavaScript into it"))
}

// nothingFetched answers for an app that took the reload, or lost it, and asked for no JavaScript.
func (r *reloading) nothingFetched(ctx context.Context, out map[string]any, expect string, before bool, seconds float64) map[string]any {
	out["ok"], out["reloaded"] = false, false
	delete(out, "settle_wait_s")
	took := fmt.Sprintf("within %d s of the reload", int(seconds+0.5))
	if before && r.e.labelOnScreen(ctx, expect, 0) {
		out["error"], out["label_on_screen"] = notReloaded, true
		out["message"] = fmt.Sprintf("no new bundle %s; %q was already on screen before it", took, expect)
		return r.e.withNext(out, nil, nextstep.Words("when --expect names text that your edit added, Fast Refresh already applied it (exit 3 means only this); "+
			"when the label was there before the edit, nothing reloaded: check Metro (CI unset)"))
	}
	if broken := r.e.shownError(ctx, 0, r.e.askPlace(r.dir)); broken != nil {
		r.broken(out, broken)
		return out
	}
	out["error"] = "no-bundle"
	out["message"] = "the app did not ask Metro for a new bundle " + took + r.onScreen(ctx, out)
	return out
}

// onScreen says what the phone shows, for the end of a sentence, and puts the labels into out.
func (r *reloading) onScreen(ctx context.Context, out map[string]any) string {
	labels, err := r.e.labels(ctx)
	if err != nil {
		return ""
	}
	out["labels"] = labels[:min(len(labels), 3*labelsShown)]
	if said := sayLabels(labels); said != "" {
		return ". On the screen: " + said
	}
	return ". The screen shows no words"
}

func unixNow() float64 { return float64(time.Now().UnixNano()) / 1e9 }

// awaitBundle asks the session for the app's bundle request that began at or after t0 and has ended, for up to wait.
func (e *Env) awaitBundle(ctx context.Context, dir string, t0 float64, wait time.Duration) (map[string]any, error) {
	return e.controlWithin(ctx, dir, fmt.Sprintf("bundle %.6f %.3f", t0, wait.Seconds()), wait+10*time.Second)
}

// bundleInFlight is whether the app's latest bundle request began at or after t0 and is still loading.
func (e *Env) bundleInFlight(ctx context.Context, dir string, t0 float64) bool {
	status, err := e.liveSession(ctx, dir)
	if err != nil {
		return false
	}
	app, _ := status["app"].(map[string]any)
	bundle, _ := app["bundle"].(map[string]any)
	started, _ := bundle["started"].(float64)
	return started >= t0 && text(bundle, "state") == "loading"
}

// labelOnScreen is the box's wait for LABEL, given SECONDS to appear.
func (e *Env) labelOnScreen(ctx context.Context, label string, seconds int) bool {
	return ok(e.waitFor(ctx, label, time.Duration(seconds)*time.Second))
}
