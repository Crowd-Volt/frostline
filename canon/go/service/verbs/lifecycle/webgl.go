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

// webglLine is up's line about WebGL: "" when its answer says nothing of it.
func webglLine(o map[string]any) string {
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
