package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeForwards is the host's forward records: what List answers for the device it is asked about.
type fakeForwards struct {
	found   map[string]ports.ForwardList
	address string
	asked   []string
}

func (f *fakeForwards) List(_ context.Context, device string) ports.ForwardList {
	f.asked = append(f.asked, device)
	return f.found[device]
}

func (f *fakeForwards) Address(device string) string { return f.address + device }

type forwardAnswer struct {
	body map[string]json.RawMessage
	text string
	code int
}

func askForward(t *testing.T, host *fakeForwards, device, args string, human bool) forwardAnswer {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "forward")([]byte(args))
	if err != nil {
		t.Fatalf("decode %s: %v", args, err)
	}
	var out, errs bytes.Buffer
	output := wire.OutputJSON
	if human {
		output = wire.OutputHuman
	}
	call := &service.Request{Verb: "forward", Args: decoded, Device: wire.DeviceID(device), Stdout: &out, Stderr: &errs, Reply: wire.ReplyText,
		Output: output, Commit: func() error { return nil }}
	clock := &fakeClock{now: time.Unix(1000, 0)}
	outcome, _ := (&Forward{Host: host, Clock: clock.Clock()}).Handle(t.Context(), call)
	got := forwardAnswer{text: out.String(), code: outcome.Code}
	_ = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got.body)
	return got
}

func TestForwardLsListsTheDevicesForwardsAndHowToAddOne(t *testing.T) {
	t.Parallel()
	row := json.RawMessage(`{"id":"web","port":8081,"name":null}`)
	gone := json.RawMessage(`{"id":"old","reach":"localhost:9","why":"the forward agent exited"}`)
	host := &fakeForwards{found: map[string]ports.ForwardList{"u1-d": {Live: []json.RawMessage{row}, Ended: []json.RawMessage{gone}}}}
	got := askForward(t, host, "u1-d", `{"action":"ls"}`, false)
	if got.code != 0 || string(got.body["ok"]) != "true" || string(got.body["device"]) != `"u1-d"` || string(got.body["cmd"]) != `"forward"` {
		t.Fatalf("answer %s", got.text)
	}
	if string(got.body["forwards"]) != `[`+string(row)+`]` || string(got.body["ended"]) != `[`+string(gone)+`]` {
		t.Errorf("forwards %s ended %s", got.body["forwards"], got.body["ended"])
	}
	var hint string
	_ = json.Unmarshal(got.body["next"], &hint)
	for _, want := range []string{"frostline login INVITE", "frostline --device u1-d forward 8081", "Linux"} {
		if !strings.Contains(hint, want) {
			t.Errorf("the next step lacks %q: %s", want, hint)
		}
	}
	if len(host.asked) != 1 || host.asked[0] != "u1-d" {
		t.Errorf("the host was asked about %v", host.asked)
	}
}

func TestForwardLsOfTheSoloSessionNamesNoDeviceAndAnEmptyListIsAnArray(t *testing.T) {
	t.Parallel()
	got := askForward(t, &fakeForwards{}, "", `{"action":"ls"}`, false)
	if string(got.body["device"]) != "null" || string(got.body["forwards"]) != "[]" || got.body["ended"] != nil {
		t.Errorf("answer %s", got.text)
	}
	var hint string
	_ = json.Unmarshal(got.body["next"], &hint)
	if !strings.Contains(hint, "frostline --device NAME forward 8081") {
		t.Errorf("hint %s", hint)
	}
}

func TestForwardAddressAnswersTheDevicesLoopbackAddress(t *testing.T) {
	t.Parallel()
	got := askForward(t, &fakeForwards{address: "127.100.0."}, "u1-d", `{"action":"address"}`, false)
	if string(got.body["address"]) != `"127.100.0.u1-d"` || string(got.body["device"]) != `"u1-d"` || got.body["forwards"] != nil {
		t.Errorf("answer %s", got.text)
	}
	if got := askForward(t, &fakeForwards{}, "u1-d", `{"action":"address","id":"8081"}`, false); got.code != 0 {
		t.Errorf("address with an id (the old client sent one): %s", got.text)
	}
}

// The core answers only what looks: the box end of a tunnel is the supervisor's, and each flag of the other actions is refused
// in words rather than ignored.
func TestForwardRefusesWhatIsNotARead(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"action":"agent","id":"x","port":1}`, `{"action":"ls","port":8081}`, `{"action":"ls","localhost":true}`,
		`{"action":"ls","id":"8081"}`, `{"action":"address","name":"api.test"}`, `{"action":"address","port":2}`} {
		host := &fakeForwards{}
		got := askForward(t, host, "u1-d", args, false)
		if got.code == 0 || string(got.body["ok"]) != "false" || string(got.body["error"]) != `"usage"` || len(host.asked) != 0 {
			t.Errorf("%s answered %s (code %d), host asked %v", args, got.text, got.code, host.asked)
		}
	}
}

func TestForwardHumanLineIsTheGenericOne(t *testing.T) {
	t.Parallel()
	got := askForward(t, &fakeForwards{address: "127.100.0."}, "", `{"action":"address"}`, true)
	if !strings.HasPrefix(got.text, "✓ forward · device None, address 127.100.0.") {
		t.Errorf("line %q", got.text)
	}
}

// A device nobody has started is answered from what its folder holds, not from nothing: a client arms its forwards first.
func TestForwardNothingRunningReadsTheFolderOfANeverStartedDevice(t *testing.T) {
	t.Parallel()
	row := json.RawMessage(`{"id":"armed","port":8081}`)
	host := &fakeForwards{found: map[string]ports.ForwardList{"u1-d": {Live: []json.RawMessage{row}}}, address: "127.100.0."}
	clock := &fakeClock{now: time.Unix(1000, 0)}
	native := (&Forward{Host: host, Clock: clock.Clock()}).Native()
	if native.NothingRunning == nil || !native.NothingRunningNamed || !native.StartScoped || !native.OwnDevice || native.Gate != service.GrantRequired {
		t.Fatalf("forward is registered as %+v", native)
	}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for action, want := range map[string]string{"ls": `"forwards":[` + string(row) + `]`, "address": `"address":"127.100.0.u1-d"`} {
		args, err := service.SchemaDecoder(&cat, "forward")([]byte(`{"action":"` + action + `"}`))
		if err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		reply := native.NothingRunning(&service.Request{Verb: "forward", Device: "u1-d", Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &out})
		if reply.Code != 0 || !strings.Contains(out.String(), want) || !strings.Contains(out.String(), `"device":"u1-d"`) {
			t.Errorf("%s answered %s (code %d)", action, out.String(), reply.Code)
		}
	}
}
