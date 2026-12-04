package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/service"
)

// settingsAsked is a ports.DeviceSettings that records what it was asked and answers with report or fails with err.
type settingsAsked struct {
	err    error
	report ports.Report
	wait   string
	asked  []string
	as     ports.RunAs
}

func (s *settingsAsked) Appearance(_ context.Context, as ports.RunAs, style, wait string) (ports.Report, error) {
	s.as, s.wait, s.asked = as, wait, append(s.asked, "appearance "+style)
	return s.report, s.err
}

func (s *settingsAsked) Rotate(_ context.Context, as ports.RunAs, orientation string) (ports.Report, error) {
	s.as, s.asked = as, append(s.asked, "rotate "+orientation)
	return s.report, s.err
}

func settingsNative(t *testing.T, h *Settings, name string) service.Native {
	t.Helper()
	for _, n := range h.Natives() {
		if n.Name == name {
			return n
		}
	}
	t.Fatalf("no %s", name)
	return service.Native{}
}

// A style or an orientation the device cannot take is refused before anything is asked of the device.
func TestDeviceSettingsRefuseAValueTheDeviceCannotTake(t *testing.T) {
	t.Parallel()
	h := &Settings{Device: &settingsAsked{}}
	for _, c := range []struct{ verb, args, message string }{
		{"device appearance", `{"style":"sepia"}`, "appearance is light or dark"},
		{"device rotate", `{"orientation":"sideways"}`, "orientation must be one of portrait, upside-down, landscape-left, landscape-right, face-up, face-down or 1..6"},
		{"device rotate", `{"orientation":"7"}`, "orientation must be one of"},
	} {
		f := settingsNative(t, h, c.verb).Usage(decoded(t, c.verb, c.args))
		if f == nil || f.Class != service.ClassUsage || !strings.HasPrefix(f.Message, c.message) {
			t.Errorf("%s %s: %+v", c.verb, c.args, f)
		}
	}
	for _, c := range []struct{ verb, args string }{
		{"device appearance", `{"style":"Dark"}`}, {"device rotate", `{"orientation":"landscape-left"}`}, {"device rotate", `{"orientation":"6"}`},
	} {
		if f := settingsNative(t, h, c.verb).Usage(decoded(t, c.verb, c.args)); f != nil {
			t.Errorf("%s %s refused: %+v", c.verb, c.args, f)
		}
	}
}

// The verbs ask the runtime on the call's device, as an agent's call when it is one, and answer with its report; a refusal of the
// runtime (no session) is answered with its own class.
func TestDeviceSettingsAskTheRuntimeOnTheCallsDevice(t *testing.T) {
	t.Parallel()
	device := &settingsAsked{report: ports.Report{"ok": json.RawMessage(`true`), "appearance": json.RawMessage(`"dark"`),
		"applied_scenes": json.RawMessage(`1`), "cmd": json.RawMessage(`"_runtime"`)}}
	h := &Settings{Device: device}
	var out statusOut
	c := &service.Request{Args: decoded(t, "device appearance", `{"style":"DARK","wait":5}`), Device: "a-1234abcd", Caller: service.Caller{RunOwnerOnly: true},
		Stdout: &out, Output: wire.OutputJSON}
	o, _ := settingsNative(t, h, "device appearance").Handle(t.Context(), c)
	var obj map[string]any
	if err := json.Unmarshal([]byte(out.String()), &obj); err != nil || o.Err != nil || obj["cmd"] != "device appearance" ||
		obj["appearance"] != "dark" || obj["applied_scenes"] != 1.0 {
		t.Fatalf("%+v %v %q", o, err, out.String())
	}
	if device.asked[0] != "appearance dark" || device.as.Device != "a-1234abcd" || !device.as.RunOwnerOnly {
		t.Fatalf("asked %v as %+v", device.asked, device.as)
	}
	if device.wait != "5" {
		t.Fatalf("wait %q", device.wait)
	}

	out.Reset()
	device.report = ports.Report{"ok": json.RawMessage(`true`), "device": json.RawMessage(`"portrait"`), "interface": json.RawMessage(`"portrait"`),
		"followed": json.RawMessage(`true`)}
	c = &service.Request{Args: decoded(t, "device rotate", `{"orientation":"portrait"}`), Device: "ro6", Stdout: &out, Output: wire.OutputHuman}
	if o, _ = settingsNative(t, h, "device rotate").Handle(t.Context(), c); o.Err != nil || device.asked[1] != "rotate portrait" ||
		device.as.RunOwnerOnly || !strings.Contains(out.String(), " device rotate · device portrait, interface portrait, followed True") {
		t.Fatalf("%+v %v %q", o, device.asked, out.String())
	}

	out.Reset()
	device.err = &ports.StopFailure{Class: "no-session", Message: "no app is running on ro6",
		Fields: map[string]json.RawMessage{"next": json.RawMessage(`"frostline up NAME"`)}}
	var errOut statusOut
	c = &service.Request{Args: decoded(t, "device rotate", `{"orientation":"portrait"}`), Device: "ro6", Stdout: &out, Stderr: &errOut, Output: wire.OutputJSON}
	if o, _ = settingsNative(t, h, "device rotate").Handle(t.Context(), c); o.Err == nil || o.Err.Code != wire.CodeNoSession ||
		!strings.Contains(out.String(), `"error":"no-session"`) || !strings.Contains(out.String(), `"cmd":"device rotate"`) {
		t.Fatalf("%+v %q", o, out.String())
	}
}

// The family registers the two verbs only when the device runtime it reads from also sets (pyruntime.Runtime does), so no caller
// reaches a handler that cannot act.
func TestDeviceSettingsNeedTheirRuntime(t *testing.T) {
	t.Parallel()
	count := func(state ports.Reader) int {
		d := &Deps{Reads: &Reads{}, Down: &Down{}, Lent: &service.Lent{}, Host: &RuntimeReads{State: state}, Record: &Record{}}
		found := 0
		for _, n := range d.Family().Verbs {
			if n.Name == "device appearance" || n.Name == "device rotate" {
				found++
			}
		}
		return found
	}
	if n := count(nil); n != 0 {
		t.Fatalf("%d registered without a device runtime", n)
	}
	if n := count(struct {
		ports.Reader
		*settingsAsked
	}{nil, &settingsAsked{}}); n != 2 {
		t.Fatalf("registered %d of the two", n)
	}
}
