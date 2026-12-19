package observeverbs

import (
	"context"
	"math"
	"strconv"
	"strings"

	"frostline/schema"
	"frostline/service"
)

// `device motion set [--attitude ROLL,PITCH,YAW] [--user-accel X,Y,Z] [--rotation X,Y,Z] | rest | status`: what the app's Core
// Motion readers get. The app's observer serves the sample (runtime/linux-ui-observer/motion_sim.m, ported from x86Sim's
// host/simmotion/simmotion.m, GPL-3.0-or-later); the sample is made here, as x86Sim's host makes it (its
// docs/protocols/MOTION.md): the attitude is CMAttitude's, Z-X-Y Euler angles of the turn from the device frame into a
// reference frame whose x points to magnetic north and z up, and gravity and the earth's field are that frame's vectors turned
// into the device frame.

const (
	motionAngleMax     = 360.0 // degrees, each of roll, pitch and yaw
	motionUserAccelMax = 8.0   // g along each axis: with gravity, inside the 16 g a phone's accelerometer reads
	motionRotationMax  = 35.0  // radians a second about each axis: a gyro's 2000 degrees a second
	motionDegreesToRad = math.Pi / 180
)

// motionGravity and motionField are the reference frame's gravity (g) and a mid latitude's earth field (microtesla: 22 north,
// 42 down), the field the observer's rest sample has.
var (
	motionGravity = [3]float64{0, 0, -1}   //nolint:gochecknoglobals // a fixed vector
	motionField   = [3]float64{22, 0, -42} //nolint:gochecknoglobals // a fixed vector
)

// motionTriple reads "X,Y,Z": three finite numbers, each at most limit from 0.
func motionTriple(text string, limit float64) ([3]float64, bool) {
	var out [3]float64
	parts := strings.Split(text, ",")
	if len(parts) != 3 {
		return out, false
	}
	for i, part := range parts {
		v, err := strconv.ParseFloat(strings.TrimSpace(part), 64)
		if err != nil || math.IsNaN(v) || math.IsInf(v, 0) || math.Abs(v) > limit {
			return out, false
		}
		out[i] = v
	}
	return out, true
}

// motionQuaternion is the attitude (w, x, y, z) of roll, pitch and yaw in degrees: yaw about z, then pitch about x, then roll
// about y, as -[CMAttitude roll], pitch and yaw read them back.
func motionQuaternion(roll, pitch, yaw float64) [4]float64 {
	half := func(degrees float64) (float64, float64) {
		return math.Cos(degrees * motionDegreesToRad / 2), math.Sin(degrees * motionDegreesToRad / 2)
	}
	cy, sy := half(yaw)
	cp, sp := half(pitch)
	cr, sr := half(roll)
	// (cy, 0, 0, sy) * (cp, sp, 0, 0) * (cr, 0, sr, 0)
	w, x, y, z := cy*cp, cy*sp, sy*sp, sy*cp
	return [4]float64{w*cr - y*sr, x*cr - z*sr, w*sr + y*cr, z*cr + x*sr}
}

// motionIntoDevice turns v, a vector of the reference frame, into the device frame: the transpose of q's rotation.
func motionIntoDevice(q [4]float64, v [3]float64) [3]float64 {
	w, x, y, z := q[0], q[1], q[2], q[3]
	r := [3][3]float64{
		{1 - 2*(y*y+z*z), 2 * (x*y - w*z), 2 * (x*z + w*y)},
		{2 * (x*y + w*z), 1 - 2*(x*x+z*z), 2 * (y*z - w*x)},
		{2 * (x*z - w*y), 2 * (y*z + w*x), 1 - 2*(x*x+y*y)},
	}
	var out [3]float64
	for i := range out {
		out[i] = r[0][i]*v[0] + r[1][i]*v[1] + r[2][i]*v[2]
	}
	return out
}

// motionSample is the observer's set command: q (w, x, y, z), user acceleration, rotation rate, field and accelerometer, the
// sixteen numbers fl_motion_parse reads, separated by single spaces.
func motionSample(attitude, userAccel, rotation [3]float64) string {
	q := motionQuaternion(attitude[0], attitude[1], attitude[2])
	gravity, field := motionIntoDevice(q, motionGravity), motionIntoDevice(q, motionField)
	values := make([]float64, 0, 16)
	values = append(values, q[:]...)
	values = append(values, userAccel[:]...)
	values = append(values, rotation[:]...)
	values = append(values, field[:]...)
	for i := range gravity {
		values = append(values, gravity[i]+userAccel[i])
	}
	words := make([]string, len(values))
	for i, v := range values {
		if math.Abs(v) < 5e-10 { // a cosine of 90 degrees: 0, never "-0.000000000"
			v = 0
		}
		words[i] = strconv.FormatFloat(v, 'f', 9, 64)
	}
	return "set " + strings.Join(words, " ")
}

// motionSensors are the sensors the observer counts reads of, by the names the reply gives them.
var motionSensors = [...]string{"accelerometer", "gyro", "magnetometer", "device_motion"} //nolint:gochecknoglobals // a fixed list

// motionAnswer is the observer's answer. Every field is the app's to write: the reply takes only the four known sensors' counts
// and an acceleration of three finite numbers.
type motionAnswer struct {
	Sensors map[string]struct {
		Starts    int64 `json:"starts"`
		Delivered int64 `json:"delivered"`
		Pulled    int64 `json:"pulled"`
	} `json:"sensors"`
	Status       string    `json:"status"`
	Off          string    `json:"off"`
	Mode         string    `json:"mode"`
	Acceleration []float64 `json:"acceleration"`
}

// motionOff is the refusal for an observer whose motion sensors are off, by its code.
func motionOff(code string) *service.Failure {
	switch code {
	case "apple-app":
		return fail("unsupported", "Apple's own apps keep the simulator's motion sensors, which read nothing; device motion moves an app of yours.")
	case "no-coremotion":
		return fail("unsupported", "The app has not loaded Core Motion, so it has no motion sensors to read.")
	case "layout":
		return fail("unsupported", "This iOS runtime's Core Motion is not the one the device's motion sensors were built for, so the app reads none.").
			With("next", encode(oldKitNext))
	}
	return fail("unsupported", "The app's observer has no motion sensors.").With("next", encode(oldKitNext))
}

// motion sets the sample the app's motion sensors read, lays the device at rest, or says what the app read.
func (v *Verbs) motion(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device motion")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceMotionArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device motion arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).With("next", encode("frostline help device motion")))
	}
	change := ""
	if args.Change != nil {
		change = *args.Change
	}
	flags := args.Attitude != nil || args.UserAccel != nil || args.Rotation != nil
	var attitude, userAccel, rotation [3]float64
	switch {
	case change != "set" && change != "rest" && change != "status":
		return usage("device motion takes set, rest or status first: device motion set --attitude 0,90,0"), nil
	case change != "set" && flags:
		return usage("device motion " + change + " takes no --attitude, --user-accel or --rotation"), nil
	}
	if args.Attitude != nil {
		if attitude, ok = motionTriple(*args.Attitude, motionAngleMax); !ok {
			return usage("--attitude is ROLL,PITCH,YAW in degrees, each from -360 to 360: --attitude 0,90,0 holds it upright"), nil
		}
	}
	if args.UserAccel != nil {
		if userAccel, ok = motionTriple(*args.UserAccel, motionUserAccelMax); !ok {
			return usage("--user-accel is X,Y,Z in g, each from -8 to 8"), nil
		}
	}
	if args.Rotation != nil {
		if rotation, ok = motionTriple(*args.Rotation, motionRotationMax); !ok {
			return usage("--rotation is X,Y,Z in radians a second, each from -35 to 35"), nil
		}
	}
	command := change
	if change == "set" {
		command = motionSample(attitude, userAccel, rotation)
	}
	var answer motionAnswer
	if reply, done := v.askObserver(ctx, c, r, "device motion", "sensor-motion", command, false, &answer); done {
		return reply, nil
	}
	if answer.Off != "" || (answer.Mode != "set" && answer.Mode != "rest") {
		return r.failed(motionOff(answer.Off)), nil
	}
	out := newObject().set("ok", true).set("change", change).set("mode", answer.Mode)
	if change == "set" {
		out.set("attitude", attitude[:])
	}
	if len(answer.Acceleration) == 3 {
		finite := true
		for _, a := range answer.Acceleration {
			finite = finite && !math.IsNaN(a) && !math.IsInf(a, 0)
		}
		if finite {
			out.set("acceleration", answer.Acceleration)
		}
	}
	sensors := newObject()
	for _, name := range motionSensors {
		read := answer.Sensors[name]
		sensors.set(name, newObject().set("starts", read.Starts).set("delivered", read.Delivered).set("pulled", read.Pulled))
	}
	return r.finish(out.set("sensors", sensors)), nil
}
