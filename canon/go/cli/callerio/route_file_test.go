package callerio_test

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/callerio"
	"frostline/schema"
)

func routed(t *testing.T, gpx string, args schema.RawArgs) (points []string, speed string, err error) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(t.TempDir(), "Trip.GPX")
	if err = os.WriteFile(file, []byte(gpx), 0o600); err != nil {
		t.Fatal(err)
	}
	args["change"], args["points"] = quote(t, "route"), quote(t, file)
	if _, err = callerio.Prepare(t.Context(), cat.Parser("device location"), args, "", false); err != nil {
		return nil, "", err
	}
	var said string
	if err = json.Unmarshal(args["points"], &said); err != nil {
		t.Fatal(err)
	}
	return strings.Fields(said), string(args["speed"]), nil
}

const gpxHead = `<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">`

func TestARouteIsReadFromAGPXFile(t *testing.T) {
	// two places 0.01 degrees of latitude apart in 100 s: 11.12 m/s; the waypoint is not the way
	track := gpxHead + `<wpt lat="1" lon="1"/><trk><trkseg><trkpt lat="37.33" lon="-122"><ele>9</ele><time>2026-01-01T10:00:00Z</time></trkpt>
		<trkpt lat="37.33" lon="-122"><time>2026-01-01T10:00:50Z</time></trkpt><trkpt lat="37.34" lon="-122"><time>2026-01-01T10:01:40Z</time></trkpt></trkseg></trk></gpx>`
	points, speed, err := routed(t, track, schema.RawArgs{})
	if err != nil || strings.Join(points, " ") != "37.330000,-122.000000 37.340000,-122.000000" || speed != "11.12" {
		t.Errorf("%q at %s: %v", points, speed, err)
	}
	if _, speed, err = routed(t, track, schema.RawArgs{"speed": json.RawMessage("3")}); err != nil || speed != "3" {
		t.Errorf("the caller's speed became %s: %v", speed, err)
	}
	// Xcode's own files have only waypoints, and need no times
	points, speed, err = routed(t, gpxHead+`<wpt lat="37.1" lon="-122.1"/><wpt lat="37.2" lon="-122.2"/></gpx>`, schema.RawArgs{})
	if err != nil || len(points) != 2 || speed != "" {
		t.Errorf("waypoints: %q at %q: %v", points, speed, err)
	}
}

func TestALongTrackKeepsItsShape(t *testing.T) {
	var gpx strings.Builder
	gpx.WriteString(gpxHead + "<trk><trkseg>")
	for i := range 5000 { // north for a while, one sharp corner, then a slow curve
		lat, lon := 50+float64(i)*1e-5, 8.0
		if i > 2000 {
			lat, lon = 50.02+0.01*math.Sin(float64(i-2000)/1000), 8+float64(i-2000)*1e-5
		}
		fmt.Fprintf(&gpx, `<trkpt lat="%.7f" lon="%.7f"/>`, lat, lon)
	}
	gpx.WriteString("</trkseg></trk></gpx>")
	points, _, err := routed(t, gpx.String(), schema.RawArgs{})
	if err != nil || len(points) != 100 || points[0] != "50.000000,8.000000" {
		t.Fatalf("%d points from %v: %v", len(points), points[:min(1, len(points))], err)
	}
	if !strings.Contains(strings.Join(points, " "), "50.020000,8.000000") {
		t.Errorf("the corner is gone: %v", points[:4])
	}
}

func TestAFileThatIsNoRouteIsRefusedWithItsReason(t *testing.T) {
	for name, tc := range map[string][2]string{
		"no points":       {gpxHead + "</gpx>", "no track, route or waypoints"},
		"one place":       {gpxHead + `<wpt lat="1" lon="1"/></gpx>`, "no track, route or waypoints"},
		"not on earth":    {gpxHead + `<wpt lat="91" lon="1"/><wpt lat="1" lon="1"/></gpx>`, "a point lies at 91,1"},
		"not a number":    {gpxHead + `<wpt lat="NaN" lon="1"/><wpt lat="1" lon="1"/></gpx>`, "a point lies at NaN,1"},
		"not XML":         {"hello <", "is not a route"},
		"a broken number": {gpxHead + `<wpt lat="x" lon="1"/></gpx>`, "is not a route"},
	} {
		if _, _, err := routed(t, tc[0], schema.RawArgs{}); err == nil || !strings.Contains(err.Error(), tc[1]) {
			t.Errorf("%s: %v", name, err)
		}
	}
	cat, _ := schema.Commands()
	args := schema.RawArgs{"change": quote(t, "route"), "points": quote(t, "/nowhere/x.gpx")}
	if _, err := callerio.Prepare(t.Context(), cat.Parser("device location"), args, "", false); err == nil || !strings.Contains(err.Error(), "no such file") {
		t.Errorf("a missing file: %v", err)
	}
}
