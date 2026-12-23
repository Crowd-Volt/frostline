package lifecycle

import (
	"slices"
	"strings"
)

// WebGLSetting is an app's saved WebGL setting, kept by bundle id: whether every up of it takes WebGL (On), and who
// decided: the app, which asked while WebGL was off (WebGLLearned), or a caller's up --variant webgl or nowebgl
// (WebGLSet). An app with no setting starts with WebGL off and may learn it. A set off is never learned again.
type WebGLSetting struct {
	By string `json:"by"`
	On bool   `json:"on"`
}

// Who decided a WebGLSetting.
const (
	WebGLLearned = "learned"
	WebGLSet     = "set"
)

// WebGLSaid is the setting a launch variant names: nowebgl, which wins as the launch takes it, or webgl. said is false
// for a variant that names neither.
func WebGLSaid(variant string) (on, said bool) {
	words := strings.FieldsFunc(variant, func(r rune) bool { return r == '+' || r == ',' || r == ' ' })
	if slices.Contains(words, "nowebgl") {
		return false, true
	}
	return true, slices.Contains(words, "webgl")
}

// Brief is the setting in a list: "WebGL on (learned)", "WebGL on (set)" or "WebGL off (set)".
func (s WebGLSetting) Brief() string {
	state := "off"
	if s.On {
		state = "on"
	}
	return "WebGL " + state + " (" + s.By + ")"
}

// Sentence is the setting as status says it, with the way to change it.
func (s WebGLSetting) Sentence() string {
	switch {
	case !s.On:
		return "off at every up of this app (set); --variant webgl turns it on"
	case s.By == WebGLLearned:
		return "on at every up of this app (learned: it asked for it); --variant nowebgl turns it off"
	}
	return "on at every up of this app (set); --variant nowebgl turns it off"
}

// WebGLDevice is what status, `relaunch` and an `up` of a running device say of the app's saved setting: On is whether
// the running launch has WebGL (nil: no running launch can be read), NextUp the saved setting when that differs. A launch
// keeps what its `up` started it with, so a setting saved or learned since reaches the app only through down and up.
// Refused is why a launch that was started with WebGL has it off all the same.
type WebGLDevice struct {
	On      *bool  `json:"on,omitempty"`
	NextUp  *bool  `json:"next_up,omitempty"`
	By      string `json:"by"`
	Refused string `json:"refused,omitempty"`
}

// WebGLNoSharedCache is one Refused: the Metal layer lends its device to WebKit only where Metal's own entry lies in iOS's shared
// cache (FLIndiumMetal.mm, fl_webgl_init), and this launch runs without that cache.
const WebGLNoSharedCache = "no-shared-cache"

// WebGLNoWebKit is the other Refused: the launcher gives WebGL only to an app that links WebKit, or that is started with the variant webkit.
const WebGLNoWebKit = "no-webkit"

// WebGLOffNoWebKit is what `status` and `up` say of such a launch. Another plain `up` would leave WebGL out again.
const WebGLOffNoWebKit = "off in this launch: this app does not link WebKit itself, so WebGL was left out. Run `frostline down`, then " +
	"`up` it again with `--variant webkit+webgl`"

// WebGLOffNoCache is what `status` and `up` say of such a launch: a page gets a context that is lost at once.
const WebGLOffNoCache = "off in this launch: iOS runs without its shared cache here, and WebGL needs it. Run `frostline wait --for cache-ready`, " +
	"then `frostline down` and `up` the app again; `frostline doctor` says what stops the cache"

// WebGLNotInLaunch is what `relaunch`, and an `up` of a running device, say of a launch without the WebGL the app's next
// up takes.
const WebGLNotInLaunch = "WebGL is not on in this launch (a launch keeps what `up` started it with). Run `frostline down`, " +
	"then `up` the app again: it starts with WebGL on (`--variant nowebgl` keeps it off)."

// WebGLStillOn is what `relaunch` says of a launch with WebGL on whose app has it saved off.
const WebGLStillOn = "WebGL is still on in this launch; the app's saved setting is off from the next `up`."

// Device is the setting beside the running launch: on says whether that launch has WebGL, known whether one could be read.
func (s WebGLSetting) Device(on, known bool) WebGLDevice {
	d := WebGLDevice{By: s.By}
	next := s.On
	if known {
		d.On = &on
	}
	if !known || on != s.On {
		d.NextUp = &next
	}
	return d
}

// WithoutWebKit is d for a launch that was asked for WebGL and left it out: the next plain `up` would do the same.
func (d WebGLDevice) WithoutWebKit() WebGLDevice {
	if d.On != nil && !*d.On {
		d.NextUp, d.Refused = nil, WebGLNoWebKit
	}
	return d
}

// Why says why a launch that was asked for WebGL has it off, and what to do; "" for no such launch.
func (d WebGLDevice) Why() string {
	switch d.Refused {
	case WebGLNoSharedCache:
		return WebGLOffNoCache
	case WebGLNoWebKit:
		return WebGLOffNoWebKit
	}
	return ""
}

// WithoutCache is d for a launch that runs without iOS's shared cache: the WebGL it was started with is refused.
func (d WebGLDevice) WithoutCache() WebGLDevice {
	if d.On != nil && *d.On {
		off := false
		d.On, d.Refused = &off, WebGLNoSharedCache
	}
	return d
}

// Missing says the running launch lacks the WebGL the next up takes.
func (d WebGLDevice) Missing() bool { return d.On != nil && !*d.On && d.NextUp != nil && *d.NextUp }

// DeviceSentence is the setting as status says it of a device. It says "on" of the running launch only when it has it.
func (s WebGLSetting) DeviceSentence(d WebGLDevice) string {
	switch {
	case d.Refused != "":
		return d.Why()
	case d.NextUp == nil:
		return s.Sentence()
	case d.Missing():
		return "off in this launch, on at next up (" + s.By + "); relaunch restarts the device to add it when it can"
	case d.On != nil && *d.On:
		return "on in this launch, off at next up (" + s.By + ")"
	case s.On:
		return "on at next up (" + s.By + "); --variant nowebgl turns it off"
	}
	return s.Sentence()
}

// WithoutWebGL is a variant without the words that name a WebGL setting: what a recipe's replay still decides of an app
// that has a saved one.
func WithoutWebGL(variant string) string {
	kept := slices.DeleteFunc(strings.Split(variant, "+"), func(w string) bool { return w == "webgl" || w == "nowebgl" })
	return strings.Join(kept, "+")
}
