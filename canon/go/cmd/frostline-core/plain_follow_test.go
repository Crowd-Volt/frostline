package main

import (
	"context"
	"sync"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/service"
)

// movedTo is a box where a plain `up` moved to device to because only tool devices were up (L4-0232 c).
type movedTo string

func (movedTo) TimeScale(context.Context, string) (model.TimeScale, error) { return 1, nil }
func (movedTo) LiveDevices(context.Context) (int, error)                   { return 1, nil }
func (movedTo) Current(context.Context, string) (string, bool)             { return "", false }
func (m movedTo) PlainDevice(context.Context) (string, error)              { return string(m), nil }

// A call that names no device acts on the device a plain `up` moved to: release-ready 12-14 (H25) measured a plain `look` after
// such an up answering "no current device session" and a plain `down` leaving the app running on d1. `up` itself, a verb that
// reads no device's session and a call that names its device are left as they are.
func TestPlainSessionVerbsFollowTheDeviceAPlainUpMovedTo(t *testing.T) {
	for _, tc := range []struct {
		moved, verb, device, want string
	}{
		{"d1", "look", "", "d1"},
		{"d1", "status", "", "d1"},
		{"d1", "tap", "", "d1"},
		{"d1", "look", "solo", "d1"}, // status names the solo session "solo": the same as naming none
		{"d1", "look", "d3", "d3"},
		{"d1", "up", "", ""},
		{"", "look", "", ""},
	} {
		t.Run(tc.verb+"/"+tc.device+"/"+tc.moved, func(t *testing.T) {
			var mu sync.Mutex
			got := map[string]string{}
			record := func(ctx context.Context, c *service.Request) (service.Reply, error) {
				mu.Lock()
				got[string(c.Verb)] = string(c.Device)
				mu.Unlock()
				return service.Reply{}, nil
			}
			b := newBoxPark(t, time.Second, map[string]service.Handler{tc.verb: record}, nil, nil, nil,
				func(cfg *service.Config, _ string) { cfg.Sessions = movedTo(tc.moved) })
			r := roundTrip(t, b.sock, call(tc.verb, tc.device, `{}`, nil))
			if r.exit != nil && r.exit.Error != nil {
				t.Fatalf("refused: %+v", r.exit.Error)
			}
			mu.Lock()
			defer mu.Unlock()
			if device, ran := got[tc.verb]; !ran || device != tc.want {
				t.Fatalf("%s ran=%t on %q, want %q", tc.verb, ran, device, tc.want)
			}
		})
	}
}

// A plain call that finds no session says which device it picked and by what rule; a call that named its device, or another
// failure, keeps its answer.
func TestAPlainCallsNoSessionAnswerNamesTheDeviceItPicked(t *testing.T) {
	for _, tc := range []struct {
		moved, device, want string
	}{
		{"", "", "no current device session on solo (" + service.PlainRule + ")"},
		{"d1", "", "no current device session on d1 (" + service.PlainRule + ")"},
		{"d1", "d3", "no current device session"},
	} {
		t.Run(tc.device+"/"+tc.moved, func(t *testing.T) {
			none := func(context.Context, *service.Request) (service.Reply, error) {
				return service.Reply{}, service.Fail(service.ClassNoSession, "no current device session")
			}
			b := newBoxPark(t, time.Second, map[string]service.Handler{"look": none}, nil, nil, nil,
				func(cfg *service.Config, _ string) { cfg.Sessions = movedTo(tc.moved) })
			r := roundTrip(t, b.sock, call("look", tc.device, `{}`, nil))
			if r.exit == nil || r.exit.Error == nil || r.exit.Error.Message != tc.want {
				t.Fatalf("answer %+v, want message %q", r.exit, tc.want)
			}
		})
	}
}
