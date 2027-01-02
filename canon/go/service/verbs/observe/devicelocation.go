package observeverbs

import (
	"context"
	"errors"
	"math"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device location set LAT,LON | route "LAT,LON LAT,LON ..." [--speed M/S] | clear`: the device's simulated location, as
// `xcrun simctl location` sets it. The display host hands it to the device's locationd (its simulated provider, as CoreSimulator
// does); a route is spaced here at one point a second along each leg and played by the host, which keeps the last point.

const (
	locationWait          = 10 * time.Second
	locationEvery         = time.Second // one route point a second
	locationSpeedDefault  = 20.0        // metres a second, a car in town (simctl's default)
	locationSpeedMin      = 0.1
	locationSpeedMax      = 1000.0
	locationWaypointsMax  = 100
	locationEarthRadiusM  = 6371000.0
	locationDegreesToRads = math.Pi / 180
)

// locationPoint is one LAT,LON as `up --location` takes it: up to 8 decimals.
var locationPoint = regexp.MustCompile(`^(-?[0-9]{1,2}(?:\.[0-9]{1,8})?),(-?[0-9]{1,3}(?:\.[0-9]{1,8})?)$`)

// parseCoordinate reads one LAT,LON inside the earth's ranges, rounded to the six decimals (about 0.1 m) the device gets.
func parseCoordinate(text string) (ports.Coordinate, bool) {
	m := locationPoint.FindStringSubmatch(text)
	if m == nil {
		return ports.Coordinate{}, false
	}
	lat, latErr := strconv.ParseFloat(m[1], 64)
	lon, lonErr := strconv.ParseFloat(m[2], 64)
	if latErr != nil || lonErr != nil || math.Abs(lat) > 90 || math.Abs(lon) > 180 {
		return ports.Coordinate{}, false
	}
	return ports.Coordinate{Latitude: math.Round(lat*1e6) / 1e6, Longitude: math.Round(lon*1e6) / 1e6}, true
}

// locationVector is c as a point on the unit sphere.
func locationVector(c ports.Coordinate) [3]float64 {
	lat, lon := c.Latitude*locationDegreesToRads, c.Longitude*locationDegreesToRads
	return [3]float64{math.Cos(lat) * math.Cos(lon), math.Cos(lat) * math.Sin(lon), math.Sin(lat)}
}

// locationAngle is the angle between two unit vectors, well conditioned at every angle (atan2 of the cross and dot products):
// near-opposite points give pi, never NaN.
func locationAngle(a, b [3]float64) float64 {
	cross := [3]float64{a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0]}
	return math.Atan2(math.Sqrt(cross[0]*cross[0]+cross[1]*cross[1]+cross[2]*cross[2]), a[0]*b[0]+a[1]*b[1]+a[2]*b[2])
}

// locationMetres is the great-circle distance from a to b.
func locationMetres(a, b ports.Coordinate) float64 {
	return locationEarthRadiusM * locationAngle(locationVector(a), locationVector(b))
}

// routePoints spaces the waypoints one second apart at speed along the great circle of each leg, from the first waypoint to the
// last, and says how far that is. A route that stays put is two points of the same place. A route past the cap comes back one
// point longer than the cap (the caller refuses it by the length alone).
func routePoints(waypoints []ports.Coordinate, speed float64) ([]ports.Coordinate, float64) {
	if len(waypoints) == 0 {
		return nil, 0
	}
	points := []ports.Coordinate{waypoints[0]}
	metres := 0.0
	for i := 1; i < len(waypoints); i++ {
		a, b := waypoints[i-1], waypoints[i]
		va, vb := locationVector(a), locationVector(b)
		angle := locationAngle(va, vb)
		leg := locationEarthRadiusM * angle
		metres += leg
		steps := math.Ceil(leg / speed)
		if float64(len(points))+steps > ports.LocationRoutePointsMax { // compared as a float: a tiny speed never overflows an int
			return make([]ports.Coordinate, ports.LocationRoutePointsMax+1), metres
		}
		for k := 1; k <= int(steps); k++ {
			if k == int(steps) {
				points = append(points, b) // the waypoint itself, not a rounding of it
				break
			}
			f := float64(k) / steps
			wa, wb := math.Sin((1-f)*angle)/math.Sin(angle), math.Sin(f*angle)/math.Sin(angle) // angle > 0: steps > 1
			x, y, z := wa*va[0]+wb*vb[0], wa*va[1]+wb*vb[1], wa*va[2]+wb*vb[2]
			points = append(points, ports.Coordinate{
				Latitude:  math.Atan2(z, math.Hypot(x, y)) / locationDegreesToRads,
				Longitude: math.Atan2(y, x) / locationDegreesToRads,
			})
		}
	}
	if len(points) == 1 {
		points = append(points, points[0])
	}
	return points, metres
}

// location sets, routes or clears the device's simulated location.
func (v *Verbs) location(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device location")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceLocationArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device location arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).WithStep(nextstep.Help("device location")))
	}
	change, points, speed := "", "", locationSpeedDefault
	if args.Change != nil {
		change = *args.Change
	}
	if args.Points != nil {
		points = *args.Points
	}
	if args.Speed != nil {
		speed = *args.Speed
	}
	var waypoints []ports.Coordinate
	for _, word := range strings.Fields(points) {
		point, valid := parseCoordinate(word)
		if !valid {
			return usage("device location takes LAT,LON points (degrees, up to 8 decimals, no spaces in one point): " +
				strconv.Quote(word) + " is not one"), nil
		}
		waypoints = append(waypoints, point)
	}
	switch {
	case change != "set" && change != "route" && change != "clear":
		return usage("device location takes set, route or clear first: device location set 37.3346,-122.0090"), nil
	case change == "set" && len(waypoints) != 1:
		return usage("device location set takes one LAT,LON: device location set 37.3346,-122.0090"), nil
	case change == "route" && (len(waypoints) < 2 || len(waypoints) > locationWaypointsMax):
		return usage("device location route takes 2 to " + strconv.Itoa(locationWaypointsMax) + " LAT,LON points in one argument: " +
			`device location route "37.3346,-122.0090 37.3317,-122.0302"`), nil
	case change == "clear" && len(waypoints) != 0:
		return usage("device location clear takes no points"), nil
	case args.Speed != nil && (change != "route" || !(speed >= locationSpeedMin && speed <= locationSpeedMax)):
		return usage("--speed is metres a second along a route, from " + strconv.FormatFloat(locationSpeedMin, 'f', -1, 64) +
			" to " + strconv.FormatFloat(locationSpeedMax, 'f', -1, 64)), nil
	}
	send, metres := waypoints, 0.0
	if change == "route" {
		send, metres = routePoints(waypoints, speed)
		if len(send) > ports.LocationRoutePointsMax {
			return usage("At " + strconv.FormatFloat(speed, 'f', -1, 64) + " m/s this route takes over " +
				strconv.Itoa((ports.LocationRoutePointsMax-1)/60) + " minutes (each leg counted in whole seconds), the longest one " +
				"route plays: raise --speed or split it into routes one after the other"), nil
		}
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device location")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	state, err := device.Location(ctx, change, send, locationEvery, locationWait)
	if err != nil {
		return r.failed(locationFailure(ctx, err)), nil
	}
	switch {
	case state.Outcome == "no-locationd":
		return r.failed(fail("unsupported", "This app does not use the location: its Info.plist has no NSLocationWhenInUseUsageDescription, so its phone runs no "+
			"location service, as iOS would never ask for the app or give it a place.").
			WithStep(startAgain.Hint("an app that has the key, without --variant"))), nil
	case state.Outcome != "done":
		return r.failed(fail("device-failed", "The display host did not set the location (outcome "+
			strconv.Quote(state.Outcome)+").")), nil
	case state.Points != len(send):
		return r.failed(fail("device-failed", "The display host took "+strconv.Itoa(state.Points)+" of the "+
			strconv.Itoa(len(send))+" points.")), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	out := newObject().set("ok", true).set("change", change)
	switch change {
	case "set":
		out.set("latitude", send[0].Latitude).set("longitude", send[0].Longitude)
	case "route":
		last := send[len(send)-1]
		out.set("points", len(send)).set("seconds", len(send)-1).set("metres", math.Round(metres)).
			set("latitude", last.Latitude).set("longitude", last.Longitude)
	}
	return r.finish(out), nil
}

// locationFailure judges a request that got no answer, as privacyFailure does: a cut-off call may have set the location, and a
// kit before the follower never answers.
func locationFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The request was cut off before the display host answered; the location may already be set.").
			WithStep(nextstep.Help("device location").Hint("it is safe to set it again"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("unsupported", "The device's display host did not answer the location request.").WithStep(oldKitNext)
	}
	if read != nil && read.Kind == ports.ReadFailed && read.Cause != nil { // SEC-2656 N5: say what failed, not "read the screen"
		return fail("device-failed", "The location request could not be written in the device's frames folder: "+read.Cause.Error()+".")
	}
	return readFailure(err)
}
