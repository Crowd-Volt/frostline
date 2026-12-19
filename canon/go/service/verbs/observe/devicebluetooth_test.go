package observeverbs

import (
	"encoding/json"
	"errors"
	"strconv"
	"strings"
	"testing"

	"frostline/ports"
)

func bluetoothDevice(state *ports.BluetoothState) *fakeDevice {
	device := toolDevice(nil)
	device.bluetooth = *state
	return device
}

func bluetoothOn() *ports.BluetoothState {
	return &ports.BluetoothState{Answered: true, Outcome: "done", Radio: "on", Peripherals: 1, Clients: 2, Scanning: 1,
		Connected: 1, Subscribed: 1, Discovered: 3, Reads: 4, Writes: 5, Notifies: 6}
}

// set sends the peripherals compacted, notify one line with the name in hex, the rest no body; the reply carries what apps did.
func TestBluetoothSendsTheCheckedRequest(t *testing.T) {
	t.Parallel()
	device := bluetoothDevice(bluetoothOn())
	peripherals := `[ {"name": "Heart", "services": [ {"uuid": "180D"} ]} ]`
	got := newRig(device).serve(t, "device bluetooth", `{"change":"set","peripherals":`+strconv.Quote(peripherals)+`}`)
	if !got.flag("ok") || !got.flag("answered") || got.str("radio") != "on" || got.str("outcome") != "done" ||
		len(device.bluetoothes) != 1 || device.bluetoothes[0] != `set:[{"name":"Heart","services":[{"uuid":"180D"}]}]` {
		t.Fatalf("set: %s %q", got.stdout, device.bluetoothes)
	}
	var app map[string]int
	if err := json.Unmarshal(got.body["app"], &app); err != nil || len(app) != 9 || app["managers"] != 2 || app["notifies"] != 6 {
		t.Fatalf("app counts: %s %v", got.body["app"], err)
	}
	got = newRig(device).serve(t, "device bluetooth", `{"change":"notify","peripheral":"Heart","characteristic":"2a37","value":"00ff"}`)
	if !got.flag("ok") || device.bluetoothes[1] != "notify:4865617274 2A37 00FF" {
		t.Fatalf("notify: %s %q", got.stdout, device.bluetoothes)
	}
	for i, change := range []string{"on", "off", "clear", "status"} {
		got = newRig(device).serve(t, "device bluetooth", `{"change":"`+change+`"}`)
		if !got.flag("ok") || got.str("change") != change || device.bluetoothes[2+i] != change+":" {
			t.Fatalf("%s: %s %q", change, got.stdout, device.bluetoothes)
		}
	}
}

// Every refusal is made before the device is asked.
func TestBluetoothRefusesBadArgumentsUnasked(t *testing.T) {
	t.Parallel()
	for name, args := range map[string]string{
		"no change":            `{}`,
		"an unknown change":    `{"change":"scan"}`,
		"set with no list":     `{"change":"set"}`,
		"set with an object":   `{"change":"set","peripherals":"{\"name\":\"a\"}"}`,
		"set with null":        `{"change":"set","peripherals":"null"}`,
		"set with no name":     `{"change":"set","peripherals":"[{\"services\":[]}]"}`,
		"set with a number":    `{"change":"set","peripherals":"[1]"}`,
		"set with a long name": `{"change":"set","peripherals":"[{\"name\":\"` + strings.Repeat("a", 65) + `\"}]"}`,
		"set with 17":          `{"change":"set","peripherals":"[` + strings.Repeat(`{\"name\":\"a\"},`, 16) + `{\"name\":\"a\"}]"}`,
		"set with too much":    `{"change":"set","peripherals":"[{\"name\":\"a\",\"pad\":\"` + strings.Repeat("a", 61<<10) + `\"}]"}`,
		"set with notify args": `{"change":"set","peripherals":"[]","value":"00"}`,
		"notify with no name":  `{"change":"notify","characteristic":"2A37","value":"00"}`,
		"notify with a bad id": `{"change":"notify","peripheral":"a","characteristic":"2A3","value":"00"}`,
		"notify with odd hex":  `{"change":"notify","peripheral":"a","characteristic":"2A37","value":"0"}`,
		"notify with no value": `{"change":"notify","peripheral":"a","characteristic":"2A37"}`,
		"notify with too much": `{"change":"notify","peripheral":"a","characteristic":"2A37","value":"` + strings.Repeat("00", 513) + `"}`,
		"notify with a list":   `{"change":"notify","peripheral":"a","characteristic":"2A37","value":"00","peripherals":"[]"}`,
		"off with options":     `{"change":"off","peripherals":"[]"}`,
		"status with a value":  `{"change":"status","value":"00"}`,
	} {
		device := bluetoothDevice(bluetoothOn())
		if got := newRig(device).serve(t, "device bluetooth", args); got.flag("ok") || got.str("error") != "usage" || len(device.bluetoothes) != 0 {
			t.Errorf("%s: %s asked %q", name, got.stdout, device.bluetoothes)
		}
	}
	long := `[{"name":"` + strings.Repeat("ü", 64) + `"}]` // 64 characters, 128 bytes: a name the stand-in takes
	device := bluetoothDevice(bluetoothOn())
	if got := newRig(device).serve(t, "device bluetooth", `{"change":"set","peripherals":`+strconv.Quote(long)+`}`); !got.flag("ok") {
		t.Errorf("a 64-character name: %s", got.stdout)
	}
}

// No stand-in yet: the radio waits in the device and the reply says so; a notification has nobody to go to.
func TestBluetoothWithNoAppSaysTheRadioWaits(t *testing.T) {
	t.Parallel()
	for _, change := range []string{"on", "off", "clear", "status"} {
		got := newRig(bluetoothDevice(&ports.BluetoothState{})).serve(t, "device bluetooth", `{"change":"`+change+`"}`)
		if !got.flag("ok") || got.flag("answered") || !strings.Contains(got.str("next"), "No app has started Bluetooth") ||
			got.body["app"] != nil || got.body["radio"] != nil {
			t.Errorf("%s: %s", change, got.stdout)
		}
	}
	got := newRig(bluetoothDevice(&ports.BluetoothState{})).serve(t, "device bluetooth",
		`{"change":"notify","peripheral":"a","characteristic":"2A37","value":"00"}`)
	if got.flag("ok") || got.str("error") != "device-failed" || !strings.Contains(got.str("message"), "no app is subscribed") {
		t.Errorf("notify: %s", got.stdout)
	}
}

// The stand-in's outcome decides the reply; a write that failed says so; an app that exited is refused unasked.
func TestBluetoothSaysWhatTheRadioDid(t *testing.T) {
	t.Parallel()
	notify := `{"change":"notify","peripheral":"a","characteristic":"2A37","value":"00"}`
	for outcome, want := range map[string]struct{ error, message string }{
		"bad-peripheral":    {error: "usage", message: "refused a peripheral"},
		"no-peripheral":     {error: "not-found", message: "no peripheral"},
		"no-characteristic": {error: "not-found", message: "no characteristic"},
		"malformed":         {error: "device-failed", message: `"malformed"`},
	} {
		state := bluetoothOn()
		state.Outcome = outcome
		if got := newRig(bluetoothDevice(state)).serve(t, "device bluetooth", notify); got.flag("ok") || got.str("error") != want.error ||
			!strings.Contains(got.str("message"), want.message) {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	stale := bluetoothOn() // status reports the last answer, whatever it was
	stale.Outcome = "no-peripheral"
	if got := newRig(bluetoothDevice(stale)).serve(t, "device bluetooth", `{"change":"status"}`); !got.flag("ok") ||
		got.str("outcome") != "no-peripheral" {
		t.Errorf("status after a refused request: %s", got.stdout)
	}
	planted := bluetoothDevice(bluetoothOn()) // a folder the guest put at bluetooth-radio
	planted.bluetoothErr = &ports.ReadError{Cause: errors.New("clear the last Bluetooth request: remove guest file: is a directory")}
	if got := newRig(planted).serve(t, "device bluetooth", `{"change":"on"}`); got.str("error") != "device-failed" ||
		!strings.Contains(got.str("message"), "could not be written") {
		t.Errorf("a planted folder: %s", got.stdout)
	}
	gone := bluetoothDevice(bluetoothOn())
	gone.exited = true
	if got := newRig(gone).serve(t, "device bluetooth", `{"change":"on"}`); got.flag("ok") || len(gone.bluetoothes) != 0 {
		t.Errorf("an app that exited: %s", got.stdout)
	}
	moved := bluetoothDevice(bluetoothOn())
	moved.checkErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := newRig(moved).serve(t, "device bluetooth", `{"change":"on"}`); got.flag("ok") {
		t.Errorf("a device that went away during the call answered ok: %s", got.stdout)
	}
}
