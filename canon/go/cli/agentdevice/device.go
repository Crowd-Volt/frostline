package agentdevice

import (
	"context"
	"encoding/json"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/domain/lazyre"
)

// urlPattern is a link `open` takes: a scheme and ://, with nothing in it that a shell, a log line or a path could misread.
var urlPattern = lazyre.New(`^[A-Za-z][A-Za-z0-9+.-]{0,63}://[!-~]+$`)

// link reports whether an open positional is a link to hand to iOS. A file: link names a path, which no request may.
func link(s string) bool {
	return len(s) <= 2048 && urlPattern.MatchString(s) && !strings.HasPrefix(strings.ToLower(s), "file:")
}

const safariBundle = "com.apple.mobilesafari"

// openLink opens a link on the device, in the app that claims it. A web link that no app claims makes the core stop the app and
// start Safari in its place, in a session of its own. The device is looked at before and after: only a Safari in a new session, where
// another app was up before, is one that this link started (browser). One that was up already is somebody's, whoever opens a link in it.
func (a *Adapter) openLink(ctx context.Context, s *session, url string) error {
	s.focus = focusUnknown
	scheme, _, _ := strings.Cut(strings.ToLower(url), ":")
	web := scheme == "http" || scheme == "https"
	var before statusReply
	if web {
		var err error
		if before, err = a.status(ctx); err != nil {
			return err
		}
	}
	if _, err := a.call(ctx, "device open-url", map[string]any{"url": url}); err != nil || !web {
		return err
	}
	after, err := a.status(ctx)
	if err != nil || !after.running(safariBundle) {
		return err
	}
	if s.bundleID != safariBundle {
		*s = session{appName: "Safari", bundleID: safariBundle, viewport: after.viewport(), lease: s.lease, browser: s.browser}
	}
	if before.up() && !before.running(safariBundle) && before.Session != "" && after.Session != before.Session {
		s.browser = after.Session
	}
	return nil
}

// leaveBrowser stops the Safari that this session's own link started, so that another app can be opened. It is the one place the
// adapter calls down, for that one session of the device and no other: an app a person or another client started stays up.
func (a *Adapter) leaveBrowser(ctx context.Context, s *session, st *statusReply) error {
	if s.browser == "" || st.Session != s.browser || !st.running(safariBundle) {
		return nil
	}
	_, err := a.call(ctx, "down", map[string]any{"session": s.browser, "wait": true})
	return err
}

// point is an x y of a request's input.
type point struct {
	X float64 `json:"x"`
	Y float64 `json:"y"`
}

const defaultHoldMs = 800

// cmdLongpress holds a target: press with --hold-ms, in the words agent-device has for it.
func cmdLongpress(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	words, hold := p.Positionals, int64(defaultHoldMs)
	// The last number is the time, unless it is the y of a point.
	if n := len(words); n == 3 || n == 2 && !numeric(words[0]) {
		if numeric(words[n-1]) {
			v, err := strconv.ParseInt(words[n-1], 10, 64)
			if err != nil || v < 0 || v > maxHoldMs {
				return nil, invalid("the time of a long press is 0 to "+strconv.Itoa(maxHoldMs)+" ms", "invalid_args")
			}
			words, hold = words[:n-1], v
		}
	}
	t, rest, err := a.targetOf(ctx, s, words, 0)
	if err != nil {
		return nil, err
	}
	if len(rest) > 0 {
		return nil, invalid("longpress takes one target and a time in ms", "invalid_args")
	}
	t.options = map[string]any{"hold_ms": hold}
	out, err := a.press(ctx, s, p, &t)
	if data, ok := out.(map[string]any); ok {
		data["gesture"], data["durationMs"] = "longpress", hold
		data["message"] = "Held for " + strconv.FormatInt(hold, 10) + " ms"
	}
	return out, err
}

const (
	swipeMs      = 300
	maxSwipes    = 50
	maxSwipeRest = 10_000
)

// swipePlan is a swipe as a client asks for it: its points, and how often and how it repeats.
type swipePlan struct {
	From    *point  `json:"from"`
	To      *point  `json:"to"`
	Pattern string  `json:"pattern"`
	Count   float64 `json:"count"`
	PauseMs float64 `json:"pauseMs"`
}

// swipeOf reads the plan from the request's input, or from four positionals and flags, as older clients send it.
func swipeOf(p *commandParams) (swipePlan, *rpcError) {
	plan := swipePlan{}
	if len(p.Input) > 0 && json.Unmarshal(p.Input, &plan) != nil {
		return plan, invalid("swipe takes from and to as x and y", "invalid_args")
	}
	if plan.From == nil && plan.To == nil && len(p.Positionals) >= 4 {
		var v [4]float64
		for i := range v {
			n, err := strconv.ParseFloat(p.Positionals[i], 64)
			if err != nil {
				return plan, invalid("swipe takes x1 y1 x2 y2", "invalid_args")
			}
			v[i] = n
		}
		plan.From, plan.To = &point{v[0], v[1]}, &point{v[2], v[3]}
		plan.Count, _, _ = flagNumber(p, "count")
		plan.PauseMs, _, _ = flagNumber(p, "pauseMs")
		plan.Pattern = flagString(p, "pattern")
	}
	if plan.Count == 0 {
		plan.Count = 1
	}
	if plan.Pattern == "" {
		plan.Pattern = "one-way"
	}
	switch {
	case plan.From == nil || plan.To == nil || !inScreen(plan.From.X) || !inScreen(plan.From.Y) || !inScreen(plan.To.X) || !inScreen(plan.To.Y):
		return plan, invalid("swipe takes x1 y1 x2 y2 on the screen", "invalid_args")
	case plan.Count < 1 || plan.Count > maxSwipes || plan.Count != math.Trunc(plan.Count):
		return plan, invalid("--count is 1 to "+strconv.Itoa(maxSwipes), "invalid_args")
	case !(plan.PauseMs >= 0 && plan.PauseMs <= maxSwipeRest):
		return plan, invalid("--pause-ms is 0 to "+strconv.Itoa(maxSwipeRest), "invalid_args")
	case plan.Pattern != "one-way" && plan.Pattern != "ping-pong":
		return plan, invalid("--pattern is one-way or ping-pong", "invalid_args")
	}
	return plan, nil
}

func cmdSwipe(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	plan, refused := swipeOf(p)
	if refused != nil {
		return nil, refused
	}
	before, started := s.nodes, a.now()
	from, to := *plan.From, *plan.To
	for i := range int(plan.Count) {
		if i > 0 {
			if err := a.rest(ctx, time.Duration(plan.PauseMs)*time.Millisecond); err != nil {
				return nil, err
			}
			if plan.Pattern == "ping-pong" {
				from, to = to, from
			}
		}
		s.focus = focusUnknown
		if _, err := a.call(ctx, "swipe", map[string]any{"x1": jsRound(from.X), "y1": jsRound(from.Y), "x2": jsRound(to.X),
			"y2": jsRound(to.Y), "ms": swipeMs}); err != nil {
			return nil, err
		}
	}
	return a.withSettle(ctx, s, p, map[string]any{"kind": "swipe", "durationMs": swipeMs, "pointerCount": 1, "from": plan.From, "to": plan.To,
		"count": plan.Count, "pauseMs": plan.PauseMs, "pattern": plan.Pattern, "message": "Swiped"}, before, started)
}

// cmdFocus taps a point, which focuses the field there.
func cmdFocus(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	if len(p.Positionals) != 2 || !numeric(p.Positionals[0]) {
		return nil, invalid("focus takes x y", "invalid_args")
	}
	return cmdPress(ctx, a, s, p)
}

func noWordsFor(p *commandParams) *rpcError {
	if len(p.Positionals) > 0 {
		return invalid(p.Command+" takes no positionals", "invalid_args")
	}
	return nil
}

// cmdHome sends the app to the background. The next open of it brings it back.
func cmdHome(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	if refused := noWordsFor(p); refused != nil {
		return nil, refused
	}
	s.focus = focusUnknown
	if _, err := a.call(ctx, "device home", map[string]any{}); err != nil {
		return nil, err
	}
	s.away = true
	return map[string]any{"action": "home", "message": "The app is in the background; open it to bring it back"}, nil
}

func cmdShake(ctx context.Context, a *Adapter, _ *session, p *commandParams) (any, error) {
	if refused := noWordsFor(p); refused != nil {
		return nil, refused
	}
	if _, err := a.call(ctx, "device shake", map[string]any{}); err != nil {
		return nil, err
	}
	return map[string]any{"action": "shake", "message": "Shaken"}, nil
}

// cmdOrientation turns the device and says whether the app turned with it.
func cmdOrientation(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	turns := map[string]string{"portrait": "portrait", "portrait-upside-down": "upside-down", "landscape-left": "landscape-left",
		"landscape-right": "landscape-right"}
	if len(p.Positionals) != 1 || turns[p.Positionals[0]] == "" {
		return nil, invalid("orientation takes portrait, portrait-upside-down, landscape-left or landscape-right", "invalid_args")
	}
	out, err := a.call(ctx, "device rotate", map[string]any{"orientation": turns[p.Positionals[0]]})
	if err != nil {
		return nil, err
	}
	var reply struct {
		Followed bool `json:"followed"`
	}
	_ = json.Unmarshal(out, &reply)
	s.viewport = [2]float64{} // the next read of the screen gives the new size
	data := map[string]any{"action": "orientation", "orientation": p.Positionals[0], "confirmed": reply.Followed, "message": "Turned to " + p.Positionals[0]}
	if !reply.Followed {
		data["warning"] = "the app did not turn with the device"
	}
	return data, nil
}

func cmdClipboard(ctx context.Context, a *Adapter, _ *session, p *commandParams) (any, error) {
	words := p.Positionals
	if len(words) == 1 && strings.EqualFold(words[0], "read") {
		out, err := a.call(ctx, "device clipboard", map[string]any{})
		if err != nil {
			return nil, err
		}
		var reply struct {
			Text string `json:"text"`
		}
		if json.Unmarshal(out, &reply) != nil {
			return nil, &rpcError{Code: codeFailed, Message: "the clipboard could not be read"}
		}
		return map[string]any{"action": "read", "text": reply.Text}, nil
	}
	if len(words) < 2 || !strings.EqualFold(words[0], "write") {
		return nil, invalid("clipboard takes read, or write and a text", "invalid_args")
	}
	text, refused := typedText(words[1:], true)
	if refused != nil {
		return nil, refused
	}
	if text == "-" { // the verb reads that as "from stdin"
		return nil, invalid("the clipboard cannot be set to a single -", "invalid_text")
	}
	if _, err := a.call(ctx, "device clipboard", map[string]any{"set": text}); err != nil {
		return nil, err
	}
	return map[string]any{"action": "write", "textLength": utf8.RuneCountInString(text), "message": typedWords("Copied", text)}, nil
}

// keyNames are agent-device's names of keys, and the core's.
var keyNames = map[string]string{"escape": "escape", "tab": "tab", "return": "return", "space": "space", "delete": "backspace",
	"left": "left", "right": "right", "up": "up", "down": "down", "home": "home", "end": "end", "page-up": "pageup", "page-down": "pagedown"}

// cmdKeyboard says whether the software keyboard is up, hides it, or presses a key.
func cmdKeyboard(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	action, words := "status", p.Positionals
	if len(words) > 0 {
		action, words = strings.ToLower(words[0]), words[1:]
	}
	switch action {
	case "get":
		action = "status"
	case "return":
		action = "enter"
	}
	known := action == "status" || action == "dismiss" || action == "enter" || action == "press"
	if !known || (action == "press") != (len(words) == 1) || len(words) > 1 {
		return nil, invalid("keyboard takes status, dismiss, enter, or press and a key", "invalid_args")
	}
	data := map[string]any{"platform": "ios", "action": action}
	switch action {
	case "enter", "press":
		key := "return"
		if action == "press" {
			key = keyNames[strings.ToLower(words[0])]
			if plain := strings.ToLower(words[0]); key == "" && len(plain) == 1 && (plain[0] >= 'a' && plain[0] <= 'z' || plain[0] >= '0' && plain[0] <= '9') {
				key = plain
			}
			if key == "" {
				return nil, &rpcError{Code: codeUnsupported, Reason: "key_unsupported", Message: "keyboard press does not know the key " +
					strconv.Quote(clip(words[0], 20)), Hint: "type types a text; keyboard press takes a letter, a digit, or a named key such as tab"}
			}
			data["key"] = words[0]
		}
		s.focus = focusUnknown
		if _, err := a.call(ctx, "key", map[string]any{"name": key}); err != nil {
			return nil, err
		}
		data["message"] = "Pressed " + key
		return data, nil
	}
	got, err := a.rows(ctx)
	if err != nil {
		return nil, err
	}
	data["visible"], data["message"] = got.keyboard, "The keyboard is hidden"
	if got.keyboard {
		data["message"] = "The keyboard is up"
	}
	if action == "status" {
		return data, nil
	}
	data["wasVisible"], data["dismissed"] = got.keyboard, false
	if !got.keyboard {
		return data, nil
	}
	s.focus = focusUnknown
	if _, err = a.call(ctx, "key", map[string]any{"name": "dismiss"}); err != nil {
		return nil, err
	}
	if got, err = a.rows(ctx); err != nil {
		return nil, err
	}
	data["visible"], data["dismissed"], data["message"] = got.keyboard, !got.keyboard, "The keyboard is hidden"
	if got.keyboard {
		return nil, &rpcError{Code: codeFailed, Reason: "keyboard_dismiss_failed", Message: "the keyboard is still up",
			Hint: "some apps bring it back; tap outside the field"}
	}
	return data, nil
}

// cmdAppstate names the app the device runs.
func cmdAppstate(ctx context.Context, a *Adapter, s *session, _ *commandParams) (any, error) {
	st, err := a.status(ctx)
	if err != nil {
		return nil, err
	}
	if !st.up() {
		return nil, &rpcError{Code: codeNoSession, Message: "no app is open on " + a.device, Hint: "agent-device open APP"}
	}
	name := st.App.Display
	if name == "" {
		name = s.appName
	}
	return map[string]any{"platform": "ios", "appName": name, "appBundleId": st.App.BundleID, "source": "session", "surface": "app"}, nil
}

// permissions are the targets of `settings permission` that the core's `device privacy` has under the same name.
var permissions = []string{"all", "camera", "microphone", "photos", "contacts", "notifications", "calendar", "location", "location-always",
	"media-library", "motion", "reminders", "siri"}

// settingCall is the core's verb for one setting.
type settingCall struct {
	verb string
	args map[string]any
	said string
}

// settingOf reads `settings NAME STATE ...`. bundle is the app a permission is for.
func settingOf(words []string, bundle string) (settingCall, *rpcError) {
	word := func(i int) string {
		if i < len(words) {
			return strings.ToLower(words[i])
		}
		return ""
	}
	privacy := func(change, service string) settingCall {
		return settingCall{verb: "device privacy", args: map[string]any{"change": change, "bundle": bundle, "service": service},
			said: "Permission " + service + ": " + change}
	}
	onOff := func(i int) (string, bool) { return word(i), word(i) == "on" || word(i) == "off" }
	switch word(0) {
	case "appearance":
		if state := word(1); len(words) == 2 && (state == "light" || state == "dark") {
			return settingCall{verb: "device appearance", args: map[string]any{"style": state}, said: "Appearance: " + state}, nil
		}
		return settingCall{}, invalid("settings appearance takes light or dark", "invalid_args")
	case "text-size":
		if len(words) == 2 {
			return settingCall{verb: "device accessibility", args: map[string]any{"text_size": word(1)}, said: "Text size: " + word(1)}, nil
		}
		return settingCall{}, invalid("settings text-size takes a size, such as large or accessibility-large", "invalid_args")
	case "location":
		if state, ok := onOff(1); ok && len(words) == 2 {
			return privacy(map[string]string{"on": "grant", "off": "revoke"}[state], "location"), nil
		}
		if len(words) == 4 && word(1) == "set" {
			lat, err1 := strconv.ParseFloat(words[2], 64)
			lon, err2 := strconv.ParseFloat(words[3], 64)
			if err1 == nil && err2 == nil && math.Abs(lat) <= 90 && math.Abs(lon) <= 180 {
				at := strconv.FormatFloat(lat, 'f', -1, 64) + "," + strconv.FormatFloat(lon, 'f', -1, 64)
				return settingCall{verb: "device location", args: map[string]any{"change": "set", "points": at}, said: "Location: " + at}, nil
			}
		}
		return settingCall{}, invalid("settings location takes on, off, or set LAT LON", "invalid_args")
	case "faceid", "touchid":
		change := map[string]string{"match": "match", "nonmatch": "no-match", "enroll": "enroll", "unenroll": "unenroll"}[word(1)]
		if change == "" || len(words) != 2 {
			return settingCall{}, invalid("settings "+word(0)+" takes match, nonmatch, enroll or unenroll", "invalid_args")
		}
		return settingCall{verb: "device face-id", args: map[string]any{"change": change}, said: word(0) + ": " + word(1)}, nil
	case "permission":
		change := map[string]string{"grant": "grant", "deny": "revoke", "reset": "reset"}[word(1)]
		if change == "" || !slices.Contains(permissions, word(2)) || len(words) > 4 || len(words) == 4 && word(3) != "full" {
			return settingCall{}, &rpcError{Code: codeInvalidArgs, Reason: "invalid_args", Message: "settings permission takes grant, deny or reset, then one of " +
				strings.Join(permissions, ", ")}
		}
		return privacy(change, word(2)), nil
	}
	return settingCall{}, &rpcError{Code: codeUnsupported, Reason: "setting_unsupported",
		Message: "this setting is not served: " + clip(word(0), 40),
		Hint:    "served: appearance, text-size, location, faceid, touchid, permission"}
}

func cmdSettings(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	st, err := a.status(ctx)
	if err != nil {
		return nil, err
	}
	var input struct {
		App string `json:"app"`
	}
	if len(p.Input) > 0 && json.Unmarshal(p.Input, &input) != nil {
		return nil, invalid("the input's app is a name", "invalid_args")
	}
	bundle := s.bundleID
	if st.App != nil {
		bundle = st.App.BundleID
		if input.App != "" && input.App != bundle && input.App != st.App.Display {
			return nil, invalid("the device runs "+bundle+", and a permission is for the app it runs", "app_not_running")
		}
	}
	setting, refused := settingOf(p.Positionals, bundle)
	if refused != nil {
		return nil, refused
	}
	if _, err := a.call(ctx, setting.verb, setting.args); err != nil {
		return nil, err
	}
	return map[string]any{"setting": strings.ToLower(p.Positionals[0]), "message": setting.said}, nil
}
