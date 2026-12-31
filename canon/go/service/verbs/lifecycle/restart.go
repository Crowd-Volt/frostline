package lifecycleverbs

// A launch keeps what its `up` started it with, so a WebGL setting saved or learned since then reaches the app only through
// a new launch. `relaunch` makes one itself (the core's own `down` and `up`, same device, same saved app data, the words the
// launch's `up` was given), unless the device holds something a new launch would end.

import (
	"cmp"
	"context"
	"encoding/json"
	"maps"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// keptField is where a session record keeps what a relaunch that starts the device again needs of its `up`.
const keptField = "up_words"

// keepContinued writes on the new launch's record the launch it takes the place of (service.ContinuedOf).
func (h *Up) keepContinued(ctx context.Context, key, session string) {
	was := service.ContinuedOf(ctx)
	if was.Since <= 0 && len(was.Sessions) == 0 || h.Sessions == nil || session == "" {
		return
	}
	fields, keys := map[string]any{"id": session}, []string{}
	if was.Since > 0 {
		fields[lifecycle.ContinuesField], keys = was.Since, append(keys, lifecycle.ContinuesField)
	}
	if len(was.Sessions) > 0 {
		fields[lifecycle.ContinuesSessionsField], keys = was.Sessions, append(keys, lifecycle.ContinuesSessionsField)
	}
	id, _ := json.Marshal(session) //nolint:errchkjson // a string
	doc, err := json.Marshal(fields)
	if err != nil {
		return
	}
	_, _ = h.Sessions.Merge(context.WithoutCancel(ctx), key, doc, keys, map[string]json.RawMessage{"id": id})
}

// keepPlainMoved marks the record of a plain up that the runtime moved to a free device because only tool devices were up
// (L4-0232 c: its answer says `moved`), over its own run only: the core then sends a call that names no device there while the
// solo session is not live (service.Server.plainDevice; #3072). An up that named its device, or did not move, marks nothing.
func (h *Up) keepPlainMoved(ctx context.Context, c *service.Request, key, session string, answer map[string]any) {
	if c.Device != "" || str(answer, "moved") == "" || key == soloKey || h.Sessions == nil || session == "" {
		return
	}
	id, _ := json.Marshal(session) //nolint:errchkjson // a string
	_, _ = h.Sessions.Merge(context.WithoutCancel(ctx), key, []byte(`{"plain_moved":true}`), []string{"plain_moved"}, map[string]json.RawMessage{"id": id})
}

// keptUp is that: the words of the call (nil when it was given launch secrets, which are never kept), the WebGL setting it
// started the app with ("on", "off", "" for none), and the app it started.
type keptUp struct {
	Words  map[string]any `json:"words,omitempty"`
	WebGL  string         `json:"webgl,omitempty"`
	Bundle string         `json:"bundle,omitempty"`
	Source string         `json:"source,omitempty"`
}

// onceWords are the words of an `up` that must not be done a second time, or that name this launch alone: a snapshot or
// another device's data copied in, a clear, a session name (single use), the key's file of a device that is private by now, and how
// the call itself waited.
var onceWords = []string{"from_device", "take_over_data", "clear_state", "force", "keychain", "keep_keychain", "name", //nolint:gochecknoglobals // a fixed list
	"no_wait", "standby", "standby_idle", "deadline", "private"}

// sessionFacts is what of a session record the restart reads.
type sessionFacts struct {
	Kept    *keptUp  `json:"up_words"`
	Variant string   `json:"variant"`
	App     ownBuild `json:"app"`
	AppData struct {
		Store string `json:"store"`
	} `json:"app_data"`
	ID         string          `json:"id"`
	Run        string          `json:"run"`
	StopBy     json.RawMessage `json:"stop_by"`
	ExecHost   json.RawMessage `json:"exec_host"`
	DevOverlay json.RawMessage `json:"dev_overlay"`
	Standby    json.RawMessage `json:"standby"` // false, null or the claim: read by claimedAt
	Sessions   []string        `json:"continues_sessions"`
	TUp        float64         `json:"t_up"`
	Continues  float64         `json:"continues_t_up"`
}

func webglWord(setting lifecycle.WebGLSetting, found bool) string {
	switch {
	case !found:
		return ""
	case setting.On:
		return "on"
	}
	return "off"
}

// upWords are a call's words as a later `up` takes them again; ok is false for a launch with secrets.
func upWords(args *schema.UpArgs, uploaded string, secrets int) (words map[string]any, ok bool) {
	if secrets > 0 || args.Secrets != nil || len(args.SecretEnv) > 0 || slices.ContainsFunc(args.AppArg, func(a schema.LaunchArg) bool { return a.Secret != nil }) {
		return nil, false
	}
	raw, err := json.Marshal(args)
	words = map[string]any{}
	if err != nil || json.Unmarshal(raw, &words) != nil {
		return nil, false
	}
	for _, word := range onceWords {
		delete(words, word)
	}
	if uploaded != "" { // an uploaded app folder is in the registry now, under this name
		delete(words, "target")
		words["app"], words["no_recipe"] = appName(uploaded), true // an `up PATH` replays no options saved for the name
	}
	return words, true
}

// keepUp writes on the record of the session an `up` made what a relaunch would need to make it again. What cannot be kept
// only means a later relaunch says to run `down` and `up`.
func (h *Up) keepUp(ctx context.Context, key, session string, args *schema.UpArgs, uploaded string, secrets int) {
	if h.Sessions == nil || h.WebGL == nil || session == "" {
		return
	}
	ctx = context.WithoutCancel(ctx)
	raw, found, err := h.Sessions.Get(ctx, key)
	var facts sessionFacts
	if err != nil || !found || json.Unmarshal(raw, &facts) != nil || facts.ID != session {
		return
	}
	kept := keptUp{Bundle: facts.App.Bundle, Source: facts.App.Path}
	kept.Words, _ = upWords(args, uploaded, secrets)
	kept.WebGL = webglWord(h.WebGL.WebGLSetting(facts.App.Bundle))
	doc, err := json.Marshal(map[string]any{keptField: kept})
	if err != nil {
		return
	}
	id, _ := json.Marshal(session) //nolint:errchkjson // a string
	_, _ = h.Sessions.Merge(ctx, key, doc, []string{keptField}, map[string]json.RawMessage{"id": id})
	h.keepContinued(ctx, key, session) // again: the launch's own writes came between
}

// restartPlan is a relaunch that has to make a new launch: the words of the next `up` and why.
type restartPlan struct {
	words   map[string]any
	release func()   // lets go of own's copy; nil: the record names no build, and the next `up` goes by the name
	own     ownBuild // the build it runs, which the next `up` starts, whatever has its name now
	by      string
	session string   // the launch that was judged: nothing else is stopped
	run     string   // its run folder
	lineage []string // its id and the ids of the launches it continues
	since   float64  // when it, or the launch it continues, began
	on      bool
	guest   bool // an agent's call on a device its session does not hold: the new launch claims nothing
}

// restartFor says whether this relaunch must start the device again to apply the WebGL setting of its app: plan is nil when
// the running launch already has it, and held says why a launch that lacks it is left running.
func (h *Relaunch) restartFor(ctx context.Context, c *service.Request, args *schema.RelaunchArgs, key string) (plan *restartPlan, held string) {
	if h.Down == nil || h.Down.Sessions == nil {
		return nil, ""
	}
	raw, found, err := h.Down.Sessions.Get(ctx, key)
	if err != nil || !found {
		return nil, ""
	}
	setting, device, has := h.webglOf(raw)
	var facts sessionFacts
	if !has || device.On == nil || device.Refused != "" || *device.On == setting.On || json.Unmarshal(raw, &facts) != nil {
		return nil, ""
	}
	kept := facts.Kept
	switch {
	case kept == nil:
		return nil, "this core does not know what the device's `up` was given"
	case kept.Bundle == facts.App.Bundle && kept.WebGL == webglWord(setting, true):
		return nil, "" // its up had this setting already and the app did not take it: another launch would not either
	case c.Origin == wire.OriginGated:
		return nil, "it is a step of another command"
	case args.App != nil || deref(args.Until) == "first-ui" || c.InputFile != nil: // the front fills --until's default, ready
		return nil, "relaunch --app and --until restart only the app (a plain `frostline relaunch` restarts the device)"
	case kept.Bundle != facts.App.Bundle || kept.Source != facts.App.Path:
		return nil, "the app was switched since the device's `up`"
	case kept.Words == nil:
		return nil, "the launch was given secrets, which are not kept"
	case given(facts.StopBy):
		return nil, "a stop of this device was already asked"
	case facts.AppData.Store == "":
		return nil, "the launch keeps no app data, which a new launch would lose"
	case given(facts.DevOverlay):
		return nil, "the launch runs a development overlay"
	case given(facts.ExecHost):
		return nil, "the device is an exec host"
	}
	if h.Owners != nil && key != soloKey {
		for _, owner := range h.Owners(ctx).Owners(key) {
			if agentsession.IsUnreadable(owner) {
				return nil, unknownOwners(key)
			}
			if string(owner) != c.Session {
				return nil, "an agent session other than this call's holds the device"
			}
		}
	}
	if h.Down.InUse != nil {
		if why := h.Down.InUse(ctx, c); why != "" {
			return nil, why
		}
	}
	own, isOwn := facts.App, facts.App.filedIn(h.AppsDir)
	var release func()
	if isOwn = isOwn && h.Add != nil && h.Add.Store != nil; isOwn {
		if release, isOwn = h.Add.Store.HoldCopy(ctx, own.Copy, own.Receipt); !isOwn {
			return nil, "the build it runs is not on this machine any more"
		}
	}
	words := maps.Clone(kept.Words)
	if variant, ok := words["variant"].(string); ok { // the saved setting decides, and the restart saves none
		if variant = lifecycle.WithoutWebGL(variant); variant == "" {
			delete(words, "variant")
		} else {
			words["variant"] = variant
		}
	}
	sameLocalhost(words, facts.Variant)
	if args.ClearState != nil && *args.ClearState {
		words["clear_state"] = true
	}
	role, _, _ := c.Holds(key)
	since := (&lifecycle.DownSession{TUp: facts.TUp, ClaimedAt: claimedAt(facts.Standby), Continues: facts.Continues}).Started()
	return &restartPlan{words: words, own: own, release: release, session: facts.ID, run: facts.Run, since: since, lineage: append([]string{facts.ID}, facts.Sessions...),
		on: setting.On, by: setting.By,
		guest: c.RunOwnerOnly && role == ""}, ""
}

// claimedAt is when a warm standby was claimed for the app, 0 for a record that is none or whose standby is not claimed: the start
// of such a launch (lifecycle.DownSession.Started), not the boot of the standby it took.
func claimedAt(standby json.RawMessage) float64 {
	var claim struct {
		At float64 `json:"claimed_at"`
	}
	if json.Unmarshal(standby, &claim) != nil {
		return 0
	}
	return claim.At
}

// given says whether a record's field holds something.
func given(field json.RawMessage) bool {
	text := string(field)
	return text != "" && text != "null" && text != "false" && text != "{}"
}

// restart stops the device and starts it again with plan's words, as the caller, and answers as `relaunch`. A `down` that
// arrives meanwhile (mark) wins: nothing more is started, and a launch already made is stopped.
func (h *Relaunch) restart(ctx context.Context, c *service.Request, started time.Time, device string, plan *restartPlan, mark *restart) (service.Reply, error) {
	step := func(ctx context.Context, verb string, words map[string]any, handle service.Handler, decode service.ArgsDecoder) (map[string]any, *service.Failure) {
		raw, err := json.Marshal(words)
		if err != nil {
			return nil, cliFail("internal", err.Error(), nil)
		}
		args, err := decode(raw)
		if err != nil {
			return nil, cliFail("internal", "relaunch could not make its own "+verb+": "+err.Error(), nil)
		}
		sub := lentCall(c, device, verb, args)
		sub.Reply, sub.Env, sub.StandsIn = wire.ReplyTyped, c.Env, true
		if plan.guest {
			sub.LeaveCustody()
		}
		reply, err := handle(ctx, sub)
		if err != nil {
			return nil, failureOf(err)
		}
		if reply.Err != nil {
			return nil, cliFail(string(reply.Err.Code), reply.Err.Message, nil)
		}
		answer := map[string]any{}
		_ = json.Unmarshal(reply.Result, &answer)
		if answer["ok"] == false {
			return nil, cliFail(str(answer, "error"), str(answer, "message"), nil)
		}
		return answer, nil
	}
	if plan.release != nil {
		defer plan.release()
	}
	state := "on"
	if !plan.on {
		state = "off"
	}
	if h.Down == nil || h.Up == nil || h.Stop == nil || h.DecodeUp == nil || h.DecodeDown == nil {
		return h.refuseLaunch(c, "relaunch", started, cliFail("internal", "relaunch cannot start the device here", nil)), nil
	}
	again := nextstep.Words("start the app again")
	if app := cmp.Or(str(plan.words, "target"), str(plan.words, "app")); app != "" {
		words := []string{"up", app}
		if runs := str(plan.words, "runtime"); runs != "" { // the word of the `up` that is made again: on its iOS
			words = append(words, "--runtime", runs)
		}
		again = nextstep.Frostline(words...)
	}
	refuse := func(f *service.Failure, next nextstep.Step) service.Reply {
		f.Step = next
		return h.refuseLaunch(c, "relaunch", started, f)
	}
	calledOff := func(what string) service.Reply {
		return refuse(cliFail("busy", "a `down` of this device arrived while relaunch was restarting it to turn WebGL "+state+": "+what, nil),
			again.Hint("the device keeps its app data"))
	}
	stop := func(ctx context.Context, why, session string) (map[string]any, *service.Failure) {
		return step(context.WithValue(ctx, restartsOwn{}, true), "down",
			map[string]any{"why": why, "wait": true, "session": session, "no_refill": true}, h.Stop, h.DecodeDown)
	}
	h.Down.ups.continuing(mark, plan.since)
	if h.Down.ups.calledOff(mark, plan.lineage) {
		return calledOff("relaunch stopped and started nothing itself"), nil
	}
	select {
	case <-ctx.Done(): // the caller went before anything was asked of the device
		return h.refuseLaunch(c, "relaunch", started, cliFail("cancelled", "relaunch was cancelled: nothing was stopped", nil)), nil
	default:
	}
	// once asked, the stop and the new launch run to their ends even when the caller has gone: half of them leaves it down
	ctx = context.WithoutCancel(ctx)
	stopped, f := stop(ctx, "relaunch: WebGL "+state, plan.session)
	if f != nil {
		f.Message = "relaunch had to stop the device to turn WebGL " + state + " and could not (a stop it asked for goes on by itself): " + f.Message
		return refuse(f, nextstep.Frostline("status").Hint("once the device is down, start the app again").Or(again)), nil
	}
	if h.Down.ups.calledOff(mark, plan.lineage) {
		return calledOff("it is left down"), nil
	}
	if stopped["already"] == true || stopped["not_current"] == true { // another call ended or replaced the launch first
		return h.refuseLaunch(c, "relaunch", started, cliFail("busy", "another call stopped or replaced the device's launch during "+
			"this relaunch: nothing was started", map[string]any{"next": nextstep.Frostline("status")})), nil
	}
	if h.Down.FinalSave != nil && plan.words["clear_state"] != true {
		if saved, why := h.Down.FinalSave(ctx, plan.run); !saved {
			return refuse(cliFail("cleanup-failed", "relaunch stopped the device to turn WebGL "+state+", and the stop could not save the "+
				"app's data ("+why+"): nothing was started. "+unsaved(why), nil),
				again.Hint("it starts from the app's last saved data")), nil
		}
	}
	start := service.Continuing(ctx, service.Continued{Since: plan.since, Sessions: plan.lineage})
	if plan.release != nil {
		start = startingOwn(start, &plan.own)
	}
	answer, f := step(start, "up", plan.words, h.Up, h.DecodeUp)
	if h.Down.ups.restarted(mark, plan.lineage) {
		if f == nil {
			if _, left := stop(ctx, "relaunch: a down arrived during its restart", str(answer, "session")); left != nil {
				left.Message = "a `down` of this device arrived while relaunch was restarting it, and the new launch could not be stopped: " + left.Message
				return refuse(left, nextstep.Frostline("status").Hint("whoever asked for the down can repeat it, with --wait")), nil
			}
		}
		return calledOff("it is left down"), nil
	}
	if f != nil {
		f.Message = "relaunch stopped the device to turn WebGL " + state + " and the new launch failed; the device is down: " + f.Message
		return refuse(f, again.Hint("the device keeps its app data")), nil
	}
	took := h.now().Sub(started).Seconds()
	answer["restarted"] = true
	answer["replaced"], answer["why"] = "device", "WebGL is turned "+state+" for this app, which a launch takes only at its `up`"
	answer["relaunch_s"] = round1(took)
	answer["webgl"] = map[string]any{"on": plan.on, "by": plan.by}
	answer["webgl_note"] = "relaunch restarted the device (down, then up) to turn WebGL " + state + " for this app, which a launch " +
		"takes only at its `up`: it took longer than a relaunch. Same device and app data; appearance, location and rotation " +
		"set since the earlier `up` are back to its own."
	return h.reply(c, "relaunch", started, answer, func(m status.Marks) []string { return relaunchLines(m, answer) })
}

// unsaved is what the answer says follows a stop that did not save the app's data. A launch whose restore was skipped (its saved data
// did not fit the prefix, or stopped at a file that cannot be read) has its own words: the next `up` skips the restore again.
func unsaved(why string) string {
	if strings.Contains(why, "restore was skipped") {
		return "This launch started without all of the app's saved data, so nothing was saved over it: what the app wrote since is lost, and `up` starts the same way (see `frostline state list`)."
	}
	return "What the app wrote since its last save is lost; `up` starts from that save."
}
