package lifecycleverbs

import (
	"fmt"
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
	recordHostCap          = 1200 // MAX_SECONDS: the host seconds a take may last
	recordCoreMaxMB        = 3840 // CORE_MAX_MB: leaves room under the 4 GiB archive for the folder's metadata
	recordMaxMotionTimeout = 600  // MAX_MOTION_TIMEOUT: app seconds
	recordDefaultSeconds   = 10.0 // a take with no --seconds asks for these (the sizing may shorten it)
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

func usageFailure(message string, next string, fields map[string]any) *service.Failure {
	if next == "" {
		next = "frostline record --help"
	}
	if fields == nil {
		fields = map[string]any{}
	}
	fields["next"] = next
	return cliFail("usage", message, fields)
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
		return 0, given, usageFailure(fmt.Sprintf("%s %s: use a number of seconds, 800ms, 1.5s, app:4s or wall:64s", what, observe.PyRepr(text)),
			"frostline help time   (durations are app time; wall: gives host time)", nil)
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
func checkRecord(args *schema.RecordArgs, scale float64, echo echoSet) *service.Failure {
	crop := args.Element != nil || args.Rect != nil
	raw := isSet(args.Raw)
	if crop && (raw || deref(args.Region) != "" || (args.Element != nil && args.Rect != nil)) {
		return usageFailure("choose one crop target, with PNG frames and without --region", "", nil)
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
			return usageFailure("--region x,y,w,h (points)", "", nil)
		}
	}
	// Either time unit requested above the wall ceiling is impossible, even before the device is resolved: app seconds can only
	// add more wall time.
	requested, given, failed := echo.seconds(args.Seconds, recordDefaultSeconds, "--seconds", 1)
	if failed != nil {
		return failed
	}
	if requested <= 0 {
		return usageFailure("--seconds must be more than 0", "", nil)
	}
	if requested > recordHostCap {
		return usageFailure(fmt.Sprintf("--seconds %s exceeds the %d host seconds a take may last", given, recordHostCap), "",
			map[string]any{"host_cap_s": recordHostCap})
	}
	if s := deref(args.Scale); s != "" && s != "native" && s != "1" && s != "2" && s != "3" {
		return usageFailure("--scale native|1|2|3", "", nil)
	}
	trimIdle := args.TrimIdle != nil
	if trimIdle {
		idle, _, err := echo.seconds(&schema.NumberOrText{Text: args.TrimIdle}, 0, "--trim-idle", scale)
		if err != nil {
			return err
		}
		if idle < 0.001 {
			return usageFailure("--trim-idle caps frame holds at a duration of at least 1 ms", "", nil)
		}
	}
	if raw && (args.VideoFormat != nil || trimIdle) {
		return usageFailure("--video-format and --trim-idle encode PNG frames. Drop --raw.", "", nil)
	}
	if args.MinFrames != nil && *args.MinFrames < 1 {
		return usageFailure("--min-frames is 1 or more (1 keeps a take of a still screen; the default 2 fails it)", "", nil)
	}
	if args.MotionTimeout != nil && !(*args.MotionTimeout > 0 && *args.MotionTimeout <= recordMaxMotionTimeout) {
		return usageFailure(fmt.Sprintf("--motion-timeout must be in (0, %d] app seconds", recordMaxMotionTimeout), "", nil)
	}
	if args.MaxMb != nil && (*args.MaxMb < 1 || *args.MaxMb > recordCoreMaxMB) {
		return usageFailure(fmt.Sprintf("--max-mb must be between 1 and %d for core recordings", recordCoreMaxMB), "", nil)
	}
	if args.Owner != nil && !ownerSpec.MatchString(*args.Owner) {
		return usageFailure("--owner is PID:START_TICKS (field 22 of /proc/PID/stat)", "frostline record DIR --background   (without --owner)", nil)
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
	raw, video := isSet(args.Raw), isSet(args.Video)
	if raw && video {
		return usageFailure("--raw writes unencoded frames and --video encodes PNGs: drop --raw (PNG is the default; a 3x raw frame is 12.6 MB)", "", nil)
	}
	if (isSet(args.Strip) || (args.Slowmo != nil && *args.Slowmo > 0)) && raw {
		return usageFailure("--strip reads PNG frames; drop --raw", "frostline record DIR --slowmo N --strip", nil)
	}
	if isSet(args.Native) && deref(args.Region) != "" {
		return usageFailure("--region is not supported with --native", "frostline record DIR --native --seconds 5", nil)
	}
	return nil
}

// checkRemote is the options a remote caller (a call that came over a serve token: service.Request.Remote) may ask for: the bounded recorder, as the core's argument
// decoder allowed it before the verb was Go's, plus --video. The options that start a native or crop recorder, a motion capture
// or a lease take scratch space outside the take's charge on the box (or change the device) and are a person's at the box. An MCP
// session's Code Mode d.record runs on the box as the member: its crops, native and motion are the run broker's own scope check
// (frostline_run_policy: a token without the verb's scope never reaches the verb), not this one.
// --motion-timeout, --strip-count and --strip-every only tune options this refuses, and arrive with their defaults.
func checkRemote(args *schema.RecordArgs) *service.Failure {
	var refused []string
	for _, option := range []struct {
		name string
		set  bool
	}{
		{"--adaptive-rate", isSet(args.AdaptiveRate)}, {"--element", args.Element != nil}, {"--rect", args.Rect != nil},
		{"--region", deref(args.Region) != ""}, {"--motion", isSet(args.Motion)},
		{"--native", isSet(args.Native)}, {"--owner", args.Owner != nil}, {"--quality", args.Quality != nil},
		{"--release-raw", isSet(args.ReleaseRaw)}, {"--slowmo", args.Slowmo != nil}, {"--start-on-motion", isSet(args.StartOnMotion)},
		{"--strip", isSet(args.Strip)},
		{"--trim-idle", args.TrimIdle != nil}, {"--video-format", args.VideoFormat != nil}, {"--watch-window", isSet(args.WatchWindow)},
	} {
		if option.set {
			refused = append(refused, option.name)
		}
	}
	if len(refused) == 0 {
		return nil
	}
	return usageFailure("not offered to a remote caller: "+strings.Join(refused, ", ")+" (a recording of a remote caller takes --seconds, --fps, --every, --max-mb, --min-frames, --no-audio, --raw, --scale and --video)",
		"frostline record DIR --seconds 5 --video", nil)
}

// TakeCaps are the most a take's folder may reach (megabytes) and hold (entries): what it is held at when its call does not bound it.
const (
	TakeCapMB     = recordCoreMaxMB
	TakeCapFrames = 50_000
)

// TakeAsk is what a record call says about how big its take can get, for the archive budget to size the take's hold from: --max-mb, else
// --seconds at the frame rate --fps or --every give. A duration it cannot read counts as none, which holds the take at the cap.
func TakeAsk(args *schema.RecordArgs) room.TakeAsk {
	ask := room.TakeAsk{Native: isSet(args.Native), Raw: isSet(args.Raw)}
	if args.MaxMb != nil {
		ask.MaxMB = *args.MaxMb
	}
	if args.Fps != nil {
		ask.FPS = *args.Fps
	}
	if args.Every != nil {
		ask.EveryMS = *args.Every
	}
	ask.NoLength = ask.Native && args.Seconds == nil
	if seconds, _, failed := (echoSet{}).seconds(args.Seconds, recordDefaultSeconds, "--seconds", 1); failed == nil {
		ask.Seconds = seconds
	}
	return ask
}
