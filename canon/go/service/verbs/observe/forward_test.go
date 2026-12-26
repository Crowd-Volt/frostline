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
	decoded, err := service.SchemaDecoder(&cat, "net")([]byte(args))
	if err != nil {
		t.Fatalf("decode %s: %v", args, err)
	}
	var out, errs bytes.Buffer
	output := wire.OutputJSON
	if human {
		output = wire.OutputHuman
	}
	call := &service.Request{Verb: "net", Args: decoded, Device: wire.DeviceID(device), Stdout: &out, Stderr: &errs, Reply: wire.ReplyText,
		Output: output, Commit: func() error { return nil }}
	clock := &fakeClock{now: time.Unix(1000, 0)}
	outcome, _ := (&Forward{Host: host, Clock: clock.Clock()}).Status(t.Context(), call)
	got := forwardAnswer{text: out.String(), code: outcome.Code}
	_ = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got.body)
	return got
}

func TestNetStatusListsTheForwardsTheAddressAndHowToAddOne(t *testing.T) {
	t.Parallel()
	row := json.RawMessage(`{"id":"web","port":8081,"name":null}`)
	gone := json.RawMessage(`{"id":"old","reach":"localhost:9","why":"the forward agent exited"}`)
	host := &fakeForwards{found: map[string]ports.ForwardList{"u1-d": {Live: []json.RawMessage{row}, Ended: []json.RawMessage{gone}}}, address: "127.100.0."}
	got := askForward(t, host, "u1-d", `{"action":"status"}`, false)
	if got.code != 0 || string(got.body["ok"]) != "true" || string(got.body["device"]) != `"u1-d"` || string(got.body["cmd"]) != `"net"` ||
		string(got.body["address"]) != `"127.100.0.u1-d"` {
		t.Fatalf("answer %s", got.text)
	}
	if string(got.body["forwards"]) != `[`+string(row)+`]` || string(got.body["ended"]) != `[`+string(gone)+`]` {
		t.Errorf("forwards %s ended %s", got.body["forwards"], got.body["ended"])
	}
	var hint string
	_ = json.Unmarshal(got.body["hint"], &hint)
	if string(got.body["next"]) != `"frostline net forward --help"` {
		t.Errorf("next %s", got.body["next"])
	}
	for _, want := range []string{"connect", "--device u1-d", "`net forward PORT`", "Linux"} {
		if !strings.Contains(hint, want) {
			t.Errorf("the next step lacks %q: %s", want, hint)
		}
	}
	if len(host.asked) != 1 || host.asked[0] != "u1-d" {
		t.Errorf("the host was asked about %v", host.asked)
	}
}

func TestNetStatusOfTheSoloSessionNamesNoDeviceAndAnEmptyListIsAnArray(t *testing.T) {
	t.Parallel()
	got := askForward(t, &fakeForwards{}, "", `{"action":"status"}`, false)
	if string(got.body["device"]) != "null" || string(got.body["forwards"]) != "[]" || got.body["ended"] != nil {
		t.Errorf("answer %s", got.text)
	}
	var hint string
	_ = json.Unmarshal(got.body["hint"], &hint)
	if hint == "" || strings.Contains(hint, "--device") || strings.Contains(hint, "NAME") {
		t.Errorf("hint %s", hint)
	}
}

// The core answers only what looks: net forward runs on the machine that holds the backend and never reaches the core as an
// action it serves, and net status takes no flag.
func TestNetStatusTakesNoFlagAndForwardIsNotTheCores(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decode := service.SchemaDecoder(&cat, "net")
	for _, args := range []string{`{"action":"status","port":8081}`, `{"action":"status","id":"8081"}`, `{"action":"nothing"}`} {
		if _, decodeErr := decode([]byte(args)); decodeErr == nil {
			t.Errorf("accepted %s", args)
		}
	}
	forward, err := decode([]byte(`{"action":"forward","port":"8081"}`))
	if err != nil {
		t.Fatal(err)
	}
	host := &fakeForwards{}
	verbs := &Verbs{Forwards: host, Clock: RealClock()}
	var out bytes.Buffer
	native := verbs.netNative()
	reply, _ := native.Handle(t.Context(), &service.Request{Verb: "net", Args: forward, Stdout: &out, Reply: wire.ReplyText, Output: wire.OutputJSON})
	if reply.Code == 0 || len(host.asked) != 0 {
		t.Errorf("net forward answered %s (code %d), host asked %v", out.String(), reply.Code, host.asked)
	}
}

func TestNetStatusHumanLineIsTheGenericOne(t *testing.T) {
	t.Parallel()
	got := askForward(t, &fakeForwards{address: "127.100.0."}, "", `{"action":"status"}`, true)
	if !strings.HasPrefix(got.text, "✓ net status · device None, address 127.100.0.") {
		t.Errorf("line %q", got.text)
	}
}
