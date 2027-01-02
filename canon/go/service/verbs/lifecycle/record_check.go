package lifecycleverbs

import (
	"fmt"
	"frostline/domain/nextstep"
	"frostline/service"
	"math"
	"regexp"
	"strconv"
	"strings"

	"frostline/domain/observe"
	"frostline/domain/room"
	"frostline/schema"
)

// The limits of a take (frostline_record).
const (
	recordHostCap        = 1200 // MAX_SECONDS: the host seconds a take may last
	recordCoreMaxMB      = 3840 // CORE_MAX_MB: leaves room under the 4 GiB archive for the folder's metadata
	recordDefaultSeconds = 10.0 // a take with no --seconds asks for these (the sizing may shorten it)
)

// durEcho is what a duration the call gave adds to the answer's time block (frostline_core.dur's DUR_ECHO), in the CLI's key order.
type durEcho struct {
	Given  string          `json:"given"`
	AppMS  observe.PyFloat `json:"app_ms"`
	WallMS observe.PyFloat `json:"wall_ms"`
}

type echoSet map[string]durEcho

var durationText = regexp.MustCompile(`^\s*(?:(app|wall)\s*:\s*)?(\d+(?:\.\d+)?)\s*(ms|s)?\s*$`)

func pyNumber(v float64, integer bool) string {
	if integer || v != math.Trunc(v) {
		return strconv.FormatFloat(v, 'f', -1, 64)
	}
	return strconv.FormatFloat(v, 'f', 1, 64)
}

func roundTo(v float64, places int) float64 {
	scale := math.Pow(10, float64(places))
	return math.RoundToEven(v*scale) / scale
}

func usageFailure(message string) *service.Failure {
	return cliFail("usage", message, map[string]any{"next": nextstep.Help("record")})
}

// seconds is frostline_core.dur for a duration in seconds: the app-time value of what the call gave, at time scale n (a bare
// number is seconds, "800ms" and "1.5s" say theirs, "wall:64s" is host time divided by the scale). It records the answer's echo.
func (e echoSet) seconds(value *schema.NumberOrText, fallback float64, what string, n float64) (app float64, given string, failed *service.Failure) {
	var text string
	switch {
	case value == nil:
		text, given = strconv.FormatFloat(fallback, 'f', -1, 64), pyNumber(fallback, false)
	case value.Number != nil:
		text, given = strconv.FormatFloat(*value.Number, 'f', -1, 64), pyNumber(*value.Number, false)
	case value.Text != nil:
		text, given = *value.Text, strings.TrimSpace(*value.Text)
	}
	match := durationText.FindStringSubmatch(text)
	if match == nil {
		return 0, given, usageFailure(fmt.Sprintf("%s %s: use a number of seconds, 800ms, 1.5s, app:4s or wall:64s", what, observe.PyRepr(text))).
			WithStep(nextstep.Frostline("help", "time").Hint("durations are app time; wall: gives host time"))
	}
	number, _ := strconv.ParseFloat(match[2], 64)
	ms := number
	if match[3] != "ms" {
		ms *= 1000
	}
	app = ms
	if match[1] == "wall" {
		app = ms / n
	}
	e[strings.ReplaceAll(strings.ReplaceAll(strings.TrimLeft(what, "-"), " ", "_"), "-", "_")] = durEcho{
		AppMS: observe.PyFloat(roundTo(app, 3)), WallMS: observe.PyFloat(roundTo(app*n, 3)), Given: given}
	return app / 1000, given, nil
}

// recordWords are the words of a start the host can judge without the device: frostline_commands.capture._record's checks in
// the order it made them, so the first refusal is the same. echo is filled as the CLI filled DUR_ECHO. Anything that needs the
// device (the sizing, the disk, the crop's target, the frame rate) is the capture step's own.
func checkRecord(args *schema.RecordArgs, echo echoSet) *service.Failure {
	crop := args.Element != nil || args.Rect != nil
	if crop && (deref(args.Region) != "" || (args.Element != nil && args.Rect != nil)) {
		return usageFailure("choose one crop target, with PNG frames and without --region")
	}
	if region := deref(args.Region); region != "" {
		parts := strings.Split(region, ",")
		ok := len(parts) == 4
		for _, part := range parts {
			if n, err := strconv.ParseFloat(strings.TrimSpace(part), 64); err != nil || math.IsNaN(n) || math.IsInf(n, 0) {
				ok = false
			}
		}
		if !ok {
			return usageFailure("--region x,y,w,h (points)")
		}
	}
	// Either time unit requested above the wall ceiling is impossible, even before the device is resolved: app seconds can only
	// add more wall time.
	requested, given, failed := echo.seconds(args.Seconds, recordDefaultSeconds, "--seconds", 1)
	if failed != nil {
		return failed
	}
	if requested <= 0 {
		return usageFailure("--seconds must be more than 0")
	}
	if requested > recordHostCap {
		return usageFailure(fmt.Sprintf("--seconds %s exceeds the %d host seconds a take may last", given, recordHostCap)).WithInt("host_cap_s", recordHostCap)
	}
	if s := deref(args.Scale); s != "" && s != "native" && s != "1" && s != "2" && s != "3" {
		return usageFailure("--scale native|1|2|3")
	}
	if isSet(args.Touches) && (!isSet(args.Video) || crop || deref(args.Region) != "") {
		return usageFailure("--touches draws the fingers into the video of the whole screen: add --video, and leave out --element, --rect and --region")
	}
	if args.MinFrames != nil && *args.MinFrames < 1 {
		return usageFailure("--min-frames is 1 or more (the default 1 keeps a take of a still screen; 2 fails it)")
	}
	if args.MaxMb != nil && (*args.MaxMb < 1 || *args.MaxMb > recordCoreMaxMB) {
		return usageFailure(fmt.Sprintf("--max-mb must be between 1 and %d for core recordings", recordCoreMaxMB))
	}
	if args.Owner != nil && !ownerSpec.MatchString(*args.Owner) {
		return usageFailure("--owner is PID:START_TICKS (field 22 of /proc/PID/stat)").
			WithStep(nextstep.Help("record").Hint("a take with --background needs no --owner"))
	}
	return nil
}

var ownerSpec = regexp.MustCompile(`^[0-9]+:[0-9]+$`)

// checkRecordSession is the checks that follow the session read (the time scale is the session's): the seconds again at that
// scale, and the options that cannot be asked together.
func checkRecordSession(args *schema.RecordArgs, scale float64, echo echoSet) *service.Failure {
	if _, _, failed := echo.seconds(args.Seconds, recordDefaultSeconds, "--seconds", scale); failed != nil {
		return failed
	}
	if isSet(args.Native) && deref(args.Region) != "" {
		return usageFailure("--region is not supported with --native").
			WithStep(nextstep.Help("record").Hint("a --native take has the whole screen: leave out --region"))
	}
	return nil
}

// checkRemote is the options a remote caller (a call that came over a serve token: service.Request.Remote) may ask for: the bounded recorder, as the core's argument
// decoder allowed it before the verb was Go's, plus --video. The options that start a native or crop recorder, a layer export
// or a lease take scratch space outside the take's charge on the box (or change the device) and are a person's at the box. An MCP
// session's Code Mode d.record runs on the box as the member: its crops, native and layers are the run broker's own scope check
// (frostline_run_policy: a token without the verb's scope never reaches the verb), not this one.
// --strip-count and --strip-every only tune options this refuses, and arrive with their defaults.
func checkRemote(args *schema.RecordArgs) *service.Failure {
	var refused []string
	for _, option := range []struct {
		name string
		set  bool
	}{
		{"--element", args.Element != nil}, {"--rect", args.Rect != nil},
		{"--region", deref(args.Region) != ""}, {"--layers", isSet(args.Layers)},
		{"--native", isSet(args.Native)}, {"--owner", args.Owner != nil},
		{"--slowmo", args.Slowmo != nil}, {"--start-on-motion", isSet(args.StartOnMotion)},
		{"--strip", isSet(args.Strip)},
	} {
		if option.set {
			refused = append(refused, option.name)
		}
	}
	if len(refused) == 0 {
		return nil
	}
	return usageFailure("not offered to a remote caller: " + strings.Join(refused, ", ") + " (a recording of a remote caller takes --seconds, --fps, --max-mb, --min-frames, --scale, --video and --touches)")
}

// TakeCaps are the most a take's folder may reach (megabytes) and hold (entries): what it is held at when its call does not bound it.
const (
	TakeCapMB     = recordCoreMaxMB
	TakeCapFrames = 50_000
)

// TakeAsk is what a record call says about how big its take can get, for the archive budget to size the take's hold from: --max-mb, and
// --seconds at the frame rate --fps gives. A duration it cannot read counts as none, which holds the take at the cap.
func TakeAsk(args *schema.RecordArgs) room.TakeAsk {
	crop := args.Element != nil || args.Rect != nil
	ask := room.TakeAsk{Native: isSet(args.Native), Crop: crop, Layers: isSet(args.Layers) || args.Slowmo != nil || crop}
	if args.MaxMb != nil {
		ask.MaxMB = *args.MaxMb
	}
	if args.Fps != nil {
		ask.FPS = *args.Fps
	}
	ask.NoLength = ask.Native && args.Seconds == nil
	if seconds, _, failed := (echoSet{}).seconds(args.Seconds, recordDefaultSeconds, "--seconds", 1); failed == nil {
		ask.Seconds = seconds
	}
	return ask
}
