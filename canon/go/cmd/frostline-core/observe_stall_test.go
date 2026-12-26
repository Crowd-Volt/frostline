package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/api/wire"
	"frostline/service"
)

func stallError(data string) error {
	// A resident's timeout, wrapped as the tree read wraps it. The message is the guest side's own text and must never be echoed.
	return fmt.Errorf("read resident tree: %w", &ctrl.RemoteError{Code: "timeout", Message: "\x1b[31mEVIL no observer result", Data: json.RawMessage(data)})
}

// soak 11-25: a timed-out read says why. The sentence is built here from three words and bounded numbers the resident reports,
// so nothing the guest could write reaches the reply.
func TestATimedOutLookSaysWhereTheTimeWent(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name  string
		data  string
		state string
		want  []string
	}{
		{"the main thread has not started it", `{"read_state":"queued","waited_ms":5200,"taken":true,"started":false,"text_cmd":3}`,
			"queued", []string{"the app's main thread has not started the read after 5.2 s", "(busy or blocked)"}},
		{"two reads in a row not started: blocked", `{"read_state":"blocked","waited_ms":5200,"taken":true,"started":false,"text_cmd":4}`,
			"blocked", []string{"has not started this read or the one before it (blocked)"}},
		{"started late and not finished", `{"read_state":"walking","waited_ms":5400,"queued_ms":4800,"taken":true,"started":true}`,
			"walking", []string{"the read started after 4.8 s in the app's main-thread queue", "has not finished after 5.4 s"}},
		{"started with no queue time", `{"read_state":"walking","waited_ms":5400}`, "walking", []string{"the app's main thread has not finished the read after 5.4 s"}},
		{"not picked up", `{"read_state":"no-pickup","waited_ms":10000}`, "no-pickup", []string{"did not pick the read up in 10.0 s", "not running"}},
	} {
		out := captureFailure("d1", stallError(tc.data))
		if out.Err == nil || out.Err.Code != wire.CodeDeadline || out.Code != 5 {
			t.Fatalf("%s: outcome %+v", tc.name, out)
		}
		for _, want := range tc.want {
			if !strings.Contains(out.Err.Message, want) {
				t.Errorf("%s: message %q lacks %q", tc.name, out.Err.Message, want)
			}
		}
		if strings.Contains(out.Err.Message, "EVIL") {
			t.Errorf("%s: the resident's own text reached the message: %q", tc.name, out.Err.Message)
		}
		var json1, human bytes.Buffer
		renderObservationFailure(&service.Request{Verb: "look", Reply: wire.ReplyText, Output: wire.OutputJSON, Stdout: &json1, Stderr: &bytes.Buffer{}}, out)
		renderObservationFailure(&service.Request{Verb: "look", Reply: wire.ReplyText, Output: wire.OutputHuman, Stdout: &bytes.Buffer{}, Stderr: &human}, out)
		var reply map[string]any
		if err := json.Unmarshal(json1.Bytes(), &reply); err != nil {
			t.Fatalf("%s: %v (%q)", tc.name, err, json1.String())
		}
		if reply["error"] != "timeout" || reply["read_state"] != tc.state || reply["ok"] != false || reply["next"] == "" || reply["waited_ms"] == nil {
			t.Errorf("%s: reply %v", tc.name, reply)
		}
		if (tc.state == "walking" && strings.Contains(tc.data, "queued_ms")) != (reply["queued_ms"] != nil) {
			t.Errorf("%s: queued_ms in the reply %v", tc.name, reply["queued_ms"])
		}
		next, _ := reply["next"].(string)
		switch tc.state {
		case "blocked":
			if next != "frostline --device d1 relaunch" {
				t.Errorf("%s: a blocked app gets a relaunch first: %q", tc.name, next)
			}
		case "queued", "walking":
			if or, _ := reply["or"].([]any); next != "frostline --device d1 wait --still --timeout 20" || len(or) != 1 || or[0] != "frostline --device d1 relaunch" {
				t.Errorf("%s: a wait, or else a relaunch: %v", tc.name, reply)
			}
		}
		if strings.Contains(out.Err.Message, "CPU") {
			t.Errorf("%s: nothing measures the host's load: %q", tc.name, out.Err.Message)
		}
		if !strings.Contains(human.String(), "Next:") || strings.Contains(human.String(), "EVIL") {
			t.Errorf("%s: human reply %q", tc.name, human.String())
		}
	}
}

// A timeout whose data is missing, from an older resident, or not what the resident writes keeps the plain answer.
func TestATimeoutWithoutAUsableReportKeepsThePlainAnswer(t *testing.T) {
	t.Parallel()
	for name, data := range map[string]string{
		"no data": ``, "null": `null`, "not an object": `[1]`, "an unknown state": `{"read_state":"stuck","waited_ms":5}`,
		"no state": `{"waited_ms":5}`, "a state in the wrong type": `{"read_state":1,"waited_ms":5}`,
		"a negative wait": `{"read_state":"queued","waited_ms":-1}`, "a wait past a day": `{"read_state":"queued","waited_ms":86400001}`,
		"a huge wait": `{"read_state":"queued","waited_ms":1e300}`, "a negative queue": `{"read_state":"walking","waited_ms":5,"queued_ms":-4}`,
		"a queue past a day": `{"read_state":"walking","waited_ms":5,"queued_ms":86400001}`, "a wait as text": `{"read_state":"queued","waited_ms":"5000"}`,
	} {
		out := captureFailure("d1", stallError(data))
		if out.Err == nil || out.Err.Code != wire.CodeDeadline || out.Err.Message != "the observation timed out" || len(out.Err.Data) != 0 {
			t.Errorf("%s: %+v", name, out.Err)
		}
	}
	plain := captureFailure("d1", fmt.Errorf("read: %w", &ctrl.RemoteError{Code: "device-failed", Message: "x", Data: json.RawMessage(`{"read_state":"queued","waited_ms":5}`)}))
	if plain.Err == nil || plain.Err.Code != wire.CodeDeviceFailure {
		t.Errorf("only a timeout carries the report: %+v", plain.Err)
	}
}
