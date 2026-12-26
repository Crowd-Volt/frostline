package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
)

// Missing test 2: the solo device ("") is the store's "@solo" record, and a named device its own key.
func TestOfDeviceReadsTheSoloDeviceAsTheSoloKey(t *testing.T) {
	h := &Down{Sessions: newDown(t, map[string]string{soloKey: `{"id":"solo1"}`, "d1": `{"id":"s1"}`})}
	for device, want := range map[string]string{"": `{"id":"solo1"}`, "d1": `{"id":"s1"}`} {
		raw, found, err := h.OfDevice(context.Background(), device)
		if err != nil || !found || string(raw) != want {
			t.Fatalf("OfDevice(%q) = %s, %v, %v; want %s", device, raw, found, err, want)
		}
	}
	if _, found, err := h.OfDevice(context.Background(), "d2"); err != nil || found {
		t.Fatalf("OfDevice of a device with no record = %v, %v", found, err)
	}
}

func gdtL1Reads(t *testing.T, docs map[string]string) Reads { t.Helper(); return psReads(t, docs) }

// Missing test 3: ForegroundLive (frostline_core._bg_fg_live) is true for a booting or running session of any device but the
// background one; ended, failed and dead-supervisor records and the background device itself do not count.
func TestForegroundLiveCountsAnyLiveDeviceButTheBackgroundOne(t *testing.T) {
	const live = `{"id":"s1","state":"ready","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	const booting = `{"id":"s1","state":"launching","t_up":1099,"supervisor_pid":4242,"supervisor_t":1099.5}`
	const ended = `{"id":"s1","state":"ended","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	const failed = `{"id":"s1","state":"failed","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	const dead = `{"id":"s1","state":"ready","t_up":1000,"supervisor_pid":9999,"supervisor_t":1}`
	cases := map[string]struct {
		docs map[string]string
		want bool
	}{
		"none":                     {nil, false},
		"a running device":         {map[string]string{"d1": live}, true},
		"a booting device":         {map[string]string{"d1": booting}, true},
		"the solo device":          {map[string]string{soloKey: live}, true},
		"only the background":      {map[string]string{bgDevice: live}, false},
		"the background and d1":    {map[string]string{bgDevice: live, "d1": live}, true},
		"an ended device":          {map[string]string{"d1": ended}, false},
		"a failed device":          {map[string]string{"d1": failed}, false},
		"a dead supervisor":        {map[string]string{"d1": dead}, false},
		"the other internal job":   {map[string]string{lsDevice: live}, true},
		"ended next to a live one": {map[string]string{"d1": ended, "d2": live}, true},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			r := gdtL1Reads(t, c.docs)
			got, err := r.ForegroundLive(context.Background())
			if err != nil || got != c.want {
				t.Fatalf("ForegroundLive = %v, %v; want %v", got, err, c.want)
			}
		})
	}
}

// The clean-up of old records waits while a phone starts: before its first picture, whoever started it, but not for the background one.
func TestStartingIsAPhoneBeforeItsFirstPicture(t *testing.T) {
	rec := func(state string) string {
		return `{"id":"s1","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5,"state":"` + state + `"}`
	}
	for name, c := range map[string]struct {
		docs map[string]string
		want bool
	}{
		"none":                     {nil, false},
		"booting":                  {map[string]string{"d1": rec("booting")}, true},
		"launching beside a ready": {map[string]string{"d0": rec("ready"), "d1": rec("launching")}, true},
		"relaunching":              {map[string]string{"d1": rec("relaunching")}, true},
		"its first picture came":   {map[string]string{"d1": rec("first-ui")}, false},
		"ready":                    {map[string]string{"d1": rec("ready")}, false},
		"the background's own":     {map[string]string{bgDevice: rec("booting")}, false},
	} {
		t.Run(name, func(t *testing.T) {
			r := gdtL1Reads(t, c.docs)
			if got, err := r.Starting(t.Context()); err != nil || got != c.want {
				t.Fatalf("Starting = %v, %v; want %v", got, err, c.want)
			}
		})
	}
}

// A recording waits for a machine without a device that is up. The warm pool's standby does not count until somebody takes it.
func TestDeviceUpLeavesOutTheStandbysNobodyTook(t *testing.T) {
	rec := func(rest string) string {
		return `{"id":"s1","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5` + rest + `}`
	}
	for name, c := range map[string]struct {
		docs map[string]string
		want bool
	}{
		"none":                  {nil, false},
		"a running device":      {map[string]string{"d1": rec(`,"state":"ready"`)}, true},
		"a free standby":        {map[string]string{"p1": rec(`,"state":"standby","standby":{"pool":true}`)}, false},
		"a standby being made":  {map[string]string{"p1": rec(`,"state":"launching","standby":{"pool":true,"claimed_at":null}`)}, false},
		"a standby taken":       {map[string]string{"p1": rec(`,"state":"ready","standby":{"pool":true,"claimed_at":1099}`)}, true},
		"beside a free standby": {map[string]string{"p1": rec(`,"state":"standby","standby":{"pool":true}`), "d1": rec(`,"state":"ready"`)}, true},
		"the background device": {map[string]string{bgDevice: rec(`,"state":"ready"`)}, false},
		"an ended device":       {map[string]string{"d1": rec(`,"state":"ended"`)}, false},
	} {
		t.Run(name, func(t *testing.T) {
			r := gdtL1Reads(t, c.docs)
			if got, err := r.DeviceUp(context.Background()); err != nil || got != c.want {
				t.Fatalf("DeviceUp = %v, %v; want %v", got, err, c.want)
			}
		})
	}
}

func TestForegroundLiveAnswersTheStoreError(t *testing.T) {
	r := gdtL1Reads(t, nil)
	boom := errors.New("store down")
	r.Sessions = func(context.Context) (map[string]json.RawMessage, error) { return nil, boom }
	if live, err := r.ForegroundLive(context.Background()); !errors.Is(err, boom) || live {
		t.Fatalf("ForegroundLive = %v, %v; want the store's error", live, err)
	}
}
