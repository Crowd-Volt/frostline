package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

type fakePauser struct {
	err    error
	paused map[model.DeviceID]bool
	calls  []string
}

func (f *fakePauser) Pause(_ context.Context, d model.DeviceID) (bool, error) {
	f.calls = append(f.calls, "pause "+string(d))
	if f.err != nil {
		return false, f.err
	}
	already := f.paused[d]
	f.paused[d] = true
	return already, nil
}

func (f *fakePauser) Resume(_ context.Context, d model.DeviceID) (bool, error) {
	f.calls = append(f.calls, "resume "+string(d))
	if f.err != nil {
		return false, f.err
	}
	already := !f.paused[d]
	f.paused[d] = false
	return already, nil
}

func (f *fakePauser) Paused(_ context.Context, d model.DeviceID) (bool, error) {
	return f.paused[d], nil
}

// pauseCall runs verb on device and gives its JSON reply (or refusal) and whether the gate was told to forget the device.
func pauseCall(t *testing.T, p *fakePauser, verb, device string) (map[string]any, []string) {
	t.Helper()
	var forgot []string
	h := &Pause{Pauser: p, Forget: func(d string) { forgot = append(forgot, d) }, Reads: Reads{}}
	natives := map[string]service.Handler{}
	for _, n := range h.Natives() {
		natives[n.Name] = n.Handle
	}
	var buf bytes.Buffer
	c := &service.Request{Stdout: &buf, Output: wire.OutputJSON, Device: wire.DeviceID(device)}
	reply, err := natives[verb](t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	if reply.Err != nil && buf.Len() == 0 {
		buf.Write(reply.Err.Data)
	}
	var out map[string]any
	if err := json.Unmarshal(buf.Bytes(), &out); err != nil {
		t.Fatalf("%v %q", err, buf.String())
	}
	return out, forgot
}

func TestDevicePauseAndResumeAnswerAndMakeTheGateForget(t *testing.T) {
	p := &fakePauser{paused: map[model.DeviceID]bool{}}
	for _, step := range []struct {
		verb    string
		paused  bool
		already bool
	}{{"device pause", true, false}, {"device pause", true, true}, {"device resume", false, false}, {"device resume", false, true}} {
		out, forgot := pauseCall(t, p, step.verb, "d1")
		if out["ok"] != true || out["device"] != "d1" || out["paused"] != step.paused || out["already"] != step.already || len(forgot) != 1 || forgot[0] != "d1" {
			t.Fatalf("%s: %v, forgot %v", step.verb, out, forgot)
		}
	}
}

// A refusal says why and what to read next; the background devices are never paused; a device with no session says so.
func TestDevicePauseRefusals(t *testing.T) {
	p := &fakePauser{paused: map[model.DeviceID]bool{}, err: &ports.ErrPause{Why: "a fork is copying the device's home"}}
	if out, forgot := pauseCall(t, p, "device pause", "d1"); out["error"] != "session" || !strings.Contains(fmt.Sprint(out["message"]), "a fork is copying") ||
		out["next"] != "frostline --device d1 status" || len(forgot) != 1 {
		t.Fatalf("refused: %v %v", out, forgot)
	}
	// systemd was asked and did not confirm: the device may be paused, so the next line is resume, not status
	p.err = &ports.ErrPause{Why: "systemd did not report the device's unit frozen (FreezerState freezing)", Acted: true}
	if out, _ := pauseCall(t, p, "device pause", "d1"); out["error"] != "session" || !strings.Contains(fmt.Sprint(out["message"]), "it may be paused now") ||
		strings.Contains(fmt.Sprint(out["message"]), "nothing was done") || out["next"] != "frostline --device d1 device resume" {
		t.Fatalf("after the freeze: %v", out)
	}
	p.err = &ports.ReadError{Kind: ports.ReadNoSession}
	if out, _ := pauseCall(t, p, "device resume", ""); out["error"] != "no-session" || !strings.Contains(fmt.Sprint(out["message"]), "the device") {
		t.Fatalf("no session: %v", out)
	}
	p.err, p.calls = nil, nil
	for _, d := range []string{bgDevice, lsDevice} {
		if out, _ := pauseCall(t, p, "device pause", d); out["error"] != "usage" {
			t.Fatalf("%s: %v", d, out)
		}
	}
	if len(p.calls) != 0 {
		t.Fatalf("a background device reached the pauser: %v", p.calls)
	}
}
