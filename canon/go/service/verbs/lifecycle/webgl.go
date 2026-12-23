package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/service"
)

// webglSaved is what an up did with the WebGL setting its variant named: the setting it saved, or why it saved none.
type webglSaved struct {
	setting *lifecycle.WebGLSetting
	warning string
}

// saveWebGL keeps the WebGL setting the caller's own variant names (up --variant webgl or nowebgl) for the app of the
// launch just asked for: every later up of it follows. A step of another command changes none, as it changes no recipe.
// A variant a recipe replays is not the caller's: variant is the call's own argument.
func (h *Up) saveWebGL(ctx context.Context, c *service.Request, variant, device string, begun *ports.Launch) (saved webglSaved) {
	on, said := lifecycle.WebGLSaid(variant)
	if !said || h.WebGL == nil || c.Origin == wire.OriginGated {
		return saved
	}
	session := begun.Session
	if begun.Done != nil {
		if ok := false; json.Unmarshal(begun.Done["ok"], &ok) != nil || !ok {
			return saved
		}
		session = cmp.Or(session, rawText(begun.Done, "session"))
		device = cmp.Or(rawText(begun.Done, "device"), device)
	}
	key := cmp.Or(begun.Device, device, soloKey)
	if key == "auto" {
		key = soloKey
	}
	bundle := ""
	if r := h.read(ctx, key); r != nil && (session == "" || str(r.doc, "id") == session) {
		app, _ := r.doc["app"].(map[string]any)
		bundle = str(app, "bundle_id")
	}
	if bundle == "" {
		saved.warning = "the WebGL setting was not saved: the launch's app could not be read. Run the same up again."
		return saved
	}
	if err := h.WebGL.SetWebGL(bundle, on); err != nil {
		saved.warning = "the WebGL setting was not saved: " + err.Error()
		return saved
	}
	saved.setting = &lifecycle.WebGLSetting{On: on, By: lifecycle.WebGLSet}
	return saved
}

// tell puts what was saved in up's answer: `webgl` says it, `webgl_warning` why nothing was.
func (s webglSaved) tell(answer map[string]any) map[string]any {
	if s.setting != nil {
		answer["webgl"] = map[string]any{"on": s.setting.On, "by": s.setting.By}
	}
	if s.warning != "" {
		answer["webgl_warning"] = s.warning
	}
	return answer
}

// webglOf is the saved WebGL setting of a session record's app beside what its launch started with. found is false for an
// app with no setting.
func (r *Reads) webglOf(session []byte) (setting lifecycle.WebGLSetting, device lifecycle.WebGLDevice, found bool) {
	var doc struct {
		App struct {
			BundleID string `json:"bundle_id"`
		} `json:"app"`
		State string `json:"state"`
		Run   string `json:"run"`
		Unit  string `json:"unit"`
	}
	if r.WebGL == nil || json.Unmarshal(session, &doc) != nil || doc.App.BundleID == "" {
		return setting, device, false
	}
	if setting, found = r.WebGL.WebGLSetting(doc.App.BundleID); !found {
		return setting, device, false
	}
	on, known := false, false
	if doc.State == "ready" || doc.State == "relaunching" { // only a running launch has the app
		on, known = r.WebGL.LaunchWebGL(doc.Run)
	}
	device = setting.Device(on, known)
	if on && r.WebGL.LaunchUncached(doc.Unit) {
		device = device.WithoutCache()
	}
	if known && !on && setting.On && r.WebGL.LaunchIgnoredWebGL(doc.Run) {
		device = device.WithoutWebKit()
	}
	return setting, device, true
}

// sayRefusedWebGL is the answer of an `up` whose launch was asked for WebGL and has it off all the same: `webgl` and `webgl_note` say
// what `status` says of it, not what was saved for the app.
func (r *Reads) sayRefusedWebGL(ctx context.Context, sessions DownSessions, device string, answer map[string]any) map[string]any {
	if ok, _ := answer["ok"].(bool); !ok || sessions == nil {
		return answer
	}
	raw, found, err := sessions.Get(ctx, cmp.Or(str(answer, "device"), device, soloKey))
	if err != nil || !found {
		return answer
	}
	if _, gl, has := r.webglOf(raw); has && gl.Refused != "" {
		answer["webgl"] = map[string]any{"on": false, "by": gl.By, "refused": gl.Refused}
		answer["webgl_note"] = gl.Why() + "."
	}
	return answer
}

// sayMissingWebGL puts in an answer about a running device that its launch lacks the WebGL the app's next up takes:
// `relaunch`, and an `up` that found the app already running, start no new launch, so neither applies a setting saved or
// learned since the launch's `up`. device is the call's; the answer's own names the one a call left to be picked.
func (r *Reads) sayMissingWebGL(ctx context.Context, sessions DownSessions, device string, answer map[string]any) map[string]any {
	key := cmp.Or(str(answer, "device"), device, soloKey)
	if key == "auto" {
		key = soloKey
	}
	if ok, _ := answer["ok"].(bool); !ok || sessions == nil {
		return answer
	}
	raw, found, err := sessions.Get(ctx, key)
	if err != nil || !found {
		return answer
	}
	if _, gl, has := r.webglOf(raw); has && gl.Missing() {
		answer["webgl"] = map[string]any{"on": false, "next_up": true, "by": gl.By}
		answer["webgl_note"] = lifecycle.WebGLNotInLaunch
	}
	return answer
}

// sayHeldWebGL is sayMissingWebGL for a relaunch that would have started the device again and held says why it did not.
func (r *Reads) sayHeldWebGL(ctx context.Context, sessions DownSessions, device, held string, answer map[string]any) map[string]any {
	answer = r.sayMissingWebGL(ctx, sessions, device, answer)
	if held == "" || answer["ok"] != true {
		return answer
	}
	note, _ := answer["webgl_note"].(string)
	if note == "" { // the other direction: set off while this launch has it on
		note = lifecycle.WebGLStillOn
	}
	answer["webgl_note"] = note + " relaunch did not restart the device itself: " + held + "."
	return answer
}

// webglLine is up's and relaunch's line about WebGL: "" when the answer says nothing of it.
func webglLine(o map[string]any) string {
	if note := str(o, "webgl_note"); note != "" {
		return "  WebGL       " + note
	}
	if warning := str(o, "webgl_warning"); warning != "" {
		return "  WebGL       " + warning
	}
	gl, ok := o["webgl"].(map[string]any)
	if !ok {
		return ""
	}
	on, _ := gl["on"].(bool)
	switch str(gl, "by") {
	case lifecycle.WebGLLearned:
		return "  WebGL       on: this app asked for it in an earlier launch (--variant nowebgl turns it off)"
	case lifecycle.WebGLSet:
		if on {
			return "  WebGL       on, saved: every up of this app takes it (--variant nowebgl turns it off)"
		}
		return "  WebGL       off, saved: no up of this app takes it (--variant webgl turns it on)"
	}
	return ""
}
