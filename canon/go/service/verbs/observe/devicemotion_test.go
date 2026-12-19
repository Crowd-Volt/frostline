package observeverbs

import (
	"encoding/json"
	"math"
	"strconv"
	"strings"
	"testing"
)

const motionOK = `{"status":"ok","mode":"set","methods":35,"acceleration":[0,-1,0],` +
	`"sensors":{"accelerometer":{"starts":1,"delivered":42,"pulled":0},"gyro":{"starts":0,"delivered":0,"pulled":0},` +
	`"magnetometer":{"starts":0,"delivered":0,"pulled":0},"device_motion":{"starts":2,"delivered":7,"pulled":3}}}`

// motionEuler reads roll, pitch and yaw (degrees) back from q, as -[CMAttitude roll], pitch and yaw do.
func motionEuler(q [4]float64) (float64, float64, float64) {
	w, x, y, z := q[0], q[1], q[2], q[3]
	roll := math.Atan2(2*(w*y-x*z), 1-2*(x*x+y*y))
	pitch := math.Asin(2 * (x*w + y*z))
	yaw := math.Atan2(2*(w*z-x*y), 1-2*(x*x+z*z))
	return roll / motionDegreesToRad, pitch / motionDegreesToRad, yaw / motionDegreesToRad
}

func near(a, b float64) bool { return math.Abs(a-b) < 1e-9 }

func TestMotionAttitudeReadsBackAsCoreMotionsAngles(t *testing.T) {
	t.Parallel()
	for _, a := range [][3]float64{{0, 0, 0}, {30, 0, 0}, {0, 45, 0}, {0, 0, 120}, {-20, 35, -150}, {80, -60, 10}} {
		q := motionQuaternion(a[0], a[1], a[2])
		if n := q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]; !near(n, 1) {
			t.Fatalf("%v: |q|^2 = %v", a, n)
		}
		if r, p, y := motionEuler(q); !near(r, a[0]) || !near(p, a[1]) || !near(y, a[2]) {
			t.Errorf("%v read back as %v %v %v", a, r, p, y)
		}
	}
}

func TestMotionGravityAndFieldFollowTheAttitude(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		attitude [3]float64
		gravity  [3]float64
	}{
		{[3]float64{0, 0, 0}, [3]float64{0, 0, -1}},  // face up
		{[3]float64{0, 90, 0}, [3]float64{0, -1, 0}}, // upright in portrait: down is the device's -y
		{[3]float64{90, 0, 0}, [3]float64{1, 0, 0}},  // rolled onto its side
		{[3]float64{0, 0, 70}, [3]float64{0, 0, -1}}, // a turn about the vertical keeps gravity
	} {
		q := motionQuaternion(tc.attitude[0], tc.attitude[1], tc.attitude[2])
		g := motionIntoDevice(q, motionGravity)
		for i := range g {
			if !near(g[i], tc.gravity[i]) {
				t.Errorf("%v: gravity %v, want %v", tc.attitude, g, tc.gravity)
				break
			}
		}
	}
	if f := motionIntoDevice(motionQuaternion(0, 0, 0), motionField); f != motionField {
		t.Fatalf("face up, the field is the reference frame's: %v", f)
	}
	f := motionIntoDevice(motionQuaternion(0, 0, 90), motionField) // turned 90 degrees left: north is the device's -y
	if !near(f[0], 0) || !near(f[1], -22) || !near(f[2], -42) {
		t.Fatalf("yawed 90: %v", f)
	}
}

func TestMotionSetSendsSixteenNumbersTheObserverReads(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"sensor-motion": motionOK})
	got := newRig(device).serve(t, "device motion", `{"change":"set","attitude":"0,90,0","user_accel":"0,0.5,0","rotation":"0,0,1.5"}`)
	if !got.flag("ok") || got.str("change") != "set" || got.str("mode") != "set" || string(got.body["attitude"]) != "[0,90,0]" ||
		string(got.body["acceleration"]) != "[0,-1,0]" {
		t.Fatalf("answer %s", got.stdout)
	}
	var sensors map[string]map[string]int64
	if err := json.Unmarshal(got.body["sensors"], &sensors); err != nil || sensors["accelerometer"]["delivered"] != 42 ||
		sensors["device_motion"]["pulled"] != 3 || len(sensors) != 4 {
		t.Fatalf("sensors %s", got.body["sensors"])
	}
	if len(device.asked) != 1 || !strings.HasPrefix(device.asked[0], "sensor-motion set ") {
		t.Fatalf("asked %q", device.asked)
	}
	words := strings.Split(strings.TrimPrefix(device.asked[0], "sensor-motion set "), " ")
	if len(words) != 16 {
		t.Fatalf("%d numbers: %q", len(words), device.asked[0])
	}
	values := make([]float64, 16)
	for i, w := range words {
		// fl_motion_parse takes a minus or a digit first: no plus sign, blank, word or negative zero
		if w == "" || (w[0] != '-' && (w[0] < '0' || w[0] > '9')) || strings.HasPrefix(w, "-0.000000000") && strings.Trim(w, "-0.") == "" {
			t.Fatalf("word %d %q", i, w)
		}
		values[i], _ = strconv.ParseFloat(w, 64)
	}
	c := math.Sqrt(0.5)
	// the quaternion, the user's acceleration, the rotation rate, the field, then gravity with the user's acceleration
	want := []float64{c, c, 0, 0, 0, 0.5, 0, 0, 0, 1.5, 22, -42, 0, 0, -0.5, 0}
	for i := range want {
		if math.Abs(values[i]-want[i]) > 1e-8 {
			t.Fatalf("value %d is %v, want %v (%q)", i, values[i], want[i], device.asked[0])
		}
	}
}

func TestMotionRestAndStatusSendTheWordAlone(t *testing.T) {
	t.Parallel()
	for _, change := range []string{"rest", "status"} {
		device := toolDevice(map[string]string{"sensor-motion": strings.Replace(motionOK, `"mode":"set"`, `"mode":"rest"`, 1)})
		got := newRig(device).serve(t, "device motion", `{"change":"`+change+`"}`)
		if !got.flag("ok") || got.str("mode") != "rest" || got.body["attitude"] != nil || len(device.asked) != 1 ||
			device.asked[0] != "sensor-motion "+change {
			t.Fatalf("%s: %s asked %q", change, got.stdout, device.asked)
		}
	}
}

func TestMotionRefusesBadArgumentsBeforeAsking(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{}`,
		`{"change":"shake"}`,
		`{"change":"rest","attitude":"0,0,0"}`,
		`{"change":"status","rotation":"0,0,1"}`,
		`{"change":"set","attitude":"0,90"}`,
		`{"change":"set","attitude":"0,90,0,0"}`,
		`{"change":"set","attitude":"0,400,0"}`,
		`{"change":"set","attitude":"NaN,0,0"}`,
		`{"change":"set","attitude":"Inf,0,0"}`,
		`{"change":"set","attitude":"a,b,c"}`,
		`{"change":"set","user_accel":"0,0,9"}`,
		`{"change":"set","rotation":"36,0,0"}`,
	} {
		device := toolDevice(map[string]string{"sensor-motion": motionOK})
		got := newRig(device).serve(t, "device motion", args)
		if got.flag("ok") || got.str("error") != "usage" || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", args, got.stdout, device.asked)
		}
	}
}

func TestMotionSaysWhyTheAppHasNoSensors(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ answer, says string }{
		{`{"status":"ok","off":"apple-app"}`, "Apple's own apps"},
		{`{"status":"ok","off":"no-coremotion"}`, "has not loaded Core Motion"},
		{`{"status":"ok","off":"layout"}`, "not the one the device's motion sensors were built for"},
		{`{"status":"ok","off":"<script>"}`, "The app's observer has no motion sensors."},
		{`{"status":"ok","mode":"spinning"}`, "The app's observer has no motion sensors."},
		{`{"status":"unknown-verb"}`, "did not run device motion"},
	} {
		got := newRig(toolDevice(map[string]string{"sensor-motion": tc.answer})).serve(t, "device motion", `{"change":"status"}`)
		if got.flag("ok") || got.str("error") != "unsupported" || !strings.Contains(got.str("message"), tc.says) ||
			strings.Contains(got.stdout, "<script>") {
			t.Errorf("%s: %s", tc.answer, got.stdout)
		}
	}
}

func TestMotionTakesOnlyWhatItKnowsFromTheApp(t *testing.T) {
	t.Parallel()
	answer := `{"status":"ok","mode":"rest","acceleration":[0,1],"sensors":{"accelerometer":{"starts":1,"delivered":2,"pulled":3},` +
		`"<extra>":{"starts":9,"delivered":9,"pulled":9}}}`
	got := newRig(toolDevice(map[string]string{"sensor-motion": answer})).serve(t, "device motion", `{"change":"status"}`)
	var sensors map[string]map[string]int64
	if !got.flag("ok") || got.body["acceleration"] != nil || json.Unmarshal(got.body["sensors"], &sensors) != nil ||
		len(sensors) != 4 || sensors["accelerometer"]["pulled"] != 3 || sensors["gyro"]["starts"] != 0 || strings.Contains(got.stdout, "extra") {
		t.Fatalf("answer %s", got.stdout)
	}
}
