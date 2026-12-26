package observeverbs

import (
	"errors"
	"math"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

func locationDevice(outcome string) *fakeDevice {
	device := toolDevice(nil)
	device.location = ports.LocationState{Outcome: outcome, Points: -1}
	return device
}

// set sends one point, clear none, and route the points spaced one second apart at the speed, ending on the last waypoint.
func TestLocationSendsTheCheckedPoints(t *testing.T) {
	t.Parallel()
	device := locationDevice("done")
	got := newRig(device).serve(t, "device location", `{"change":"set","points":"37.3346,-122.009"}`)
	if !got.flag("ok") || len(device.locations) != 1 || device.locations[0].change != "set" ||
		device.locations[0].points[0] != (ports.Coordinate{Latitude: 37.3346, Longitude: -122.009}) || !strings.Contains(got.stdout, `"latitude":37.3346`) {
		t.Fatalf("set: %s %+v", got.stdout, device.locations)
	}
	got = newRig(device).serve(t, "device location", `{"change":"clear"}`)
	if !got.flag("ok") || device.locations[1].change != "clear" || len(device.locations[1].points) != 0 {
		t.Fatalf("clear: %s %+v", got.stdout, device.locations)
	}
	// 0.001 degrees of latitude is about 111 m: at 10 m/s, 12 seconds a leg, then 0.001 of longitude at the equator likewise
	got = newRig(device).serve(t, "device location", `{"change":"route","points":"0,0 0.001,0 0.001,0.001","speed":10}`)
	route := device.locations[2]
	if !got.flag("ok") || route.change != "route" || route.every != time.Second || len(route.points) != 25 ||
		route.points[0] != (ports.Coordinate{}) || route.points[24] != (ports.Coordinate{Latitude: 0.001, Longitude: 0.001}) ||
		route.points[12] != (ports.Coordinate{Latitude: 0.001}) || !strings.Contains(got.stdout, `"seconds":24`) ||
		!strings.Contains(got.stdout, `"metres":222`) {
		t.Fatalf("route: %s, %d points %+v", got.stdout, len(route.points), route.points)
	}
	for i := 1; i < len(route.points); i++ { // no step is longer than a second at the speed
		if step := locationMetres(route.points[i-1], route.points[i]); step > 10.0001 {
			t.Fatalf("step %d is %.2f m", i, step)
		}
	}
}

// A route across the antimeridian goes the short way; one that stays put is two points of the same place.
func TestARouteGoesTheShortWayAndAlwaysHasTwoPoints(t *testing.T) {
	t.Parallel()
	points, metres := routePoints([]ports.Coordinate{{Longitude: 179.9995}, {Longitude: -179.9995}}, 20)
	if len(points) != 7 || metres > 112 || points[len(points)-1].Longitude != -179.9995 {
		t.Fatalf("across the antimeridian: %.0f m, %+v", metres, points)
	}
	for _, p := range points {
		if math.Abs(p.Longitude) > 180 || math.Abs(p.Longitude) < 179.999 {
			t.Fatalf("a point off the short way: %+v", points)
		}
	}
	if still, _ := routePoints([]ports.Coordinate{{Latitude: 1}, {Latitude: 1}}, 20); len(still) != 2 || still[0] != still[1] {
		t.Fatalf("a route that stays put: %+v", still)
	}
}

// Bad words, points or speeds are refused before anything is sent.
func TestLocationRefusesBadArgumentsBeforeSendingAnything(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"change":"move","points":"1,1"}`, `{"change":"set"}`, `{"change":"set","points":"1,1 2,2"}`, `{"change":"set","points":"91,0"}`,
		`{"change":"set","points":"0,181"}`, `{"change":"set","points":"1, 1"}`, `{"change":"set","points":"1;1"}`,
		`{"change":"set","points":"1.123456789,1"}`, `{"change":"set","points":"1e1,1"}`, `{"change":"set","points":"+1,1"}`,
		`{"change":"route","points":"1,1"}`, `{"change":"route","points":"` + strings.Repeat("1,1 ", locationWaypointsMax+1) + `"}`,
		`{"change":"clear","points":"1,1"}`, `{"change":"set","points":"1,1","speed":5}`, `{"change":"route","points":"1,1 2,2","speed":0}`,
		`{"change":"route","points":"1,1 2,2","speed":-3}`, `{"change":"route","points":"1,1 2,2","speed":1001}`,
		`{"change":"route","points":"0,0 10,10","speed":1}`, // over 40 minutes
	} {
		device := locationDevice("done")
		if got := newRig(device).serve(t, "device location", args); got.flag("ok") || got.str("error") != "usage" || len(device.locations) != 0 {
			t.Errorf("%s: %s (sent %+v)", args, got.stdout, device.locations)
		}
	}
	// the longest route that plays: 2400 seconds at 1 m/s is 2400 m (0.021585 degrees of latitude is about 2400.1 m)
	if got := newRig(locationDevice("done")).serve(t, "device location", `{"change":"route","points":"0,0 0.0215,0","speed":1}`); !got.flag("ok") {
		t.Errorf("a route inside the cap: %s", got.stdout)
	}
}

// What the host did decides the reply; a host that did not answer is an old kit; an app that exited is refused.
func TestLocationSaysWhatTheHostDid(t *testing.T) {
	t.Parallel()
	args := `{"change":"set","points":"1,2"}`
	for outcome, want := range map[string]struct{ error, message string }{
		"no-locationd": {error: "unsupported", message: "no location service"},
		"malformed":    {error: "device-failed", message: `"malformed"`},
		"other-word":   {error: "device-failed", message: `"other-word"`},
	} {
		if got := newRig(locationDevice(outcome)).serve(t, "device location", args); got.flag("ok") || got.str("error") != want.error ||
			!strings.Contains(got.str("message"), want.message) {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	short := locationDevice("done")
	short.location.Points = 0
	if got := newRig(short).serve(t, "device location", args); got.flag("ok") || !strings.Contains(got.str("message"), "took 0 of the 1") {
		t.Errorf("a host that took fewer points: %s", got.stdout)
	}
	stalled := locationDevice("done")
	stalled.locationErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := newRig(stalled).serve(t, "device location", args); got.flag("ok") || got.str("error") != "unsupported" {
		t.Errorf("a stalled host: %s", got.stdout)
	}
	planted := locationDevice("done") // SEC-2656 N5: a folder the guest put at location-request
	planted.locationErr = &ports.ReadError{Cause: errors.New("clear the last location request: remove guest file: is a directory")}
	if got := newRig(planted).serve(t, "device location", args); got.str("error") != "device-failed" ||
		!strings.Contains(got.str("message"), "location request could not be written") || strings.Contains(got.str("message"), "screen") {
		t.Errorf("a planted folder: %s", got.stdout)
	}
	gone := locationDevice("done")
	gone.exited = true
	if got := newRig(gone).serve(t, "device location", args); got.flag("ok") || len(gone.locations) != 0 {
		t.Errorf("an app that exited: %s", got.stdout)
	}
	moved := locationDevice("done")
	moved.checkErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := newRig(moved).serve(t, "device location", args); got.flag("ok") {
		t.Errorf("a device that went away during the call answered ok: %s", got.stdout)
	}
}

// REV-location F2, F3, F6: a leg between near-opposite points is a distance, not NaN, so it is refused as too long; a tiny speed
// is refused by the cap, never by an overflowing count; a long leg at a high latitude follows the great circle, so no step is
// longer than a second at the speed.
func TestARouteIsMeasuredAndSpacedOnTheGreatCircle(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"change":"route","points":"10,20 -10,-160","speed":1000}`, `{"change":"route","points":"0,0 0.01,0","speed":0.01}`,
	} {
		device := locationDevice("done")
		if got := newRig(device).serve(t, "device location", args); got.flag("ok") || got.str("error") != "usage" || len(device.locations) != 0 {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
	if far, metres := routePoints([]ports.Coordinate{{Latitude: 10, Longitude: 20}, {Latitude: -10, Longitude: -160}}, 1000); len(far) <= ports.LocationRoutePointsMax ||
		math.IsNaN(metres) || metres < 2e7 {
		t.Fatalf("near-opposite points: %d points, %.0f m", len(far), metres)
	}
	if tiny, _ := routePoints([]ports.Coordinate{{}, {Latitude: 0.01}}, 1e-17); len(tiny) <= ports.LocationRoutePointsMax {
		t.Fatalf("a tiny speed: %d points", len(tiny))
	}
	high, metres := routePoints([]ports.Coordinate{{Latitude: 80}, {Latitude: 80, Longitude: 179}}, 1000)
	if len(high) == 0 || len(high) > ports.LocationRoutePointsMax || metres > 2.23e6 || high[len(high)-1] != (ports.Coordinate{Latitude: 80, Longitude: 179}) {
		t.Fatalf("a high leg: %d points, %.0f m", len(high), metres)
	}
	for i := 1; i < len(high); i++ {
		if step := locationMetres(high[i-1], high[i]); step > 1000.001 {
			t.Fatalf("step %d is %.1f m at 1000 m/s", i, step)
		}
	}
}

// REV-location N3, N5: exactly the cap plays and one point more is refused; set answers the six decimals the device gets.
func TestARouteOfExactlyTheCapPlaysAndOneMoreIsRefused(t *testing.T) {
	t.Parallel()
	a, b := ports.Coordinate{}, ports.Coordinate{Longitude: 0.1}
	leg := locationMetres(a, b)
	for _, c := range []struct {
		steps float64
		ok    bool
	}{{2399.5, true}, {2400.5, false}} { // ceil: 2400 steps (2401 points), then 2401 steps
		device := locationDevice("done")
		args := `{"change":"route","points":"0,0 0,0.1","speed":` + strconv.FormatFloat(leg/c.steps, 'f', -1, 64) + `}`
		got := newRig(device).serve(t, "device location", args)
		if got.flag("ok") != c.ok || (c.ok && len(device.locations[0].points) != ports.LocationRoutePointsMax) {
			t.Errorf("%v steps: %s", c.steps, got.stdout)
		}
	}
	device := locationDevice("done")
	got := newRig(device).serve(t, "device location", `{"change":"set","points":"37.12345678,-122.00000049"}`)
	if !strings.Contains(got.stdout, `"latitude":37.123457`) || !strings.Contains(got.stdout, `"longitude":-122,`) ||
		device.locations[0].points[0] != (ports.Coordinate{Latitude: 37.123457, Longitude: -122}) {
		t.Fatalf("set at six decimals: %s %+v", got.stdout, device.locations)
	}
}

// SEC-2656 L1: the session's bundle id comes from the app's own Info.plist. A next command never carries one that is not a
// bundle id's shape, so a pasted line cannot run words the app chose (push and privacy name it the same way).
func TestANextCommandNeverCarriesAForgedBundleID(t *testing.T) {
	t.Parallel()
	const forged = "x; touch /tmp/pwned #"
	location := locationDevice("no-locationd")
	location.session.BundleID = forged
	got := newRig(location).serve(t, "device location", `{"change":"set","points":"1,2"}`)
	if next := got.str("next"); got.str("error") != "unsupported" || strings.Contains(got.stdout, "pwned") || next != "frostline --device d1 status" {
		t.Errorf("location next with a forged bundle: %s", got.stdout)
	}
	plain := locationDevice("no-locationd")
	got = newRig(plain).serve(t, "device location", `{"change":"set","points":"1,2"}`)
	if next := got.str("next"); next != "frostline --device d1 status" || !strings.Contains(got.str("hint"), "start the app again") {
		t.Errorf("location next with a plain bundle: %q", next)
	}
	push := locationDevice("done")
	push.session.BundleID = forged
	got = newRig(push).serve(t, "device push", `{"bundle":"org.example.toy","payload_text":"{\"aps\":{\"alert\":\"hi\"}}"}`)
	if next := got.str("next"); got.str("error") != "usage" || strings.Contains(next+got.str("hint"), "pwned") || next != "frostline --device d1 status" {
		t.Errorf("push next with a forged bundle: %s", got.stdout)
	}
	privacy := locationDevice("done")
	privacy.session.BundleID = forged
	got = newRig(privacy).serve(t, "device privacy", `{"change":"grant","bundle":"org.example.toy","service":"camera"}`)
	if next := got.str("next"); got.str("error") != "usage" || strings.Contains(next+got.str("hint"), "pwned") || next != "frostline --device d1 status" {
		t.Errorf("privacy next with a forged bundle: %s", got.stdout)
	}
}

// SEC-2656 N2: the float check inside routePoints bounds memory before a leg is spaced: at the slowest speed, 100 waypoints
// half the earth apart would be about 2e8 points a leg, and the answer is cap+1 points, at once.
func TestTheSlowestFarRouteIsRefusedWithoutSpacingIt(t *testing.T) {
	t.Parallel()
	waypoints := make([]ports.Coordinate, 100)
	for i := range waypoints {
		waypoints[i] = ports.Coordinate{Latitude: 0, Longitude: float64(i%2) * 179}
	}
	start := time.Now()
	points, _ := routePoints(waypoints, 0.1)
	if len(points) != ports.LocationRoutePointsMax+1 || time.Since(start) > time.Second {
		t.Errorf("slowest far route: %d points in %s", len(points), time.Since(start))
	}
}
