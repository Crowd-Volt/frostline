package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/domain/status"
	"math"
	"path/filepath"
	"strings"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

type screenshotReply struct {
	Command     string            `json:"cmd"`
	Path        string            `json:"path"`
	SHA256      string            `json:"sha256,omitempty"`
	Width       int               `json:"w"`
	Height      int               `json:"h"`
	PNGBytes    int64             `json:"png_bytes"`
	TotalMS     int64             `json:"total_ms,omitempty"`
	Scale       uint8             `json:"scale,omitempty"`
	Native      bool              `json:"native,omitempty"`
	Orientation model.Orientation `json:"orientation,omitempty"`
	OK          bool              `json:"ok"`
}

// screenshotToCaller encodes a checked resident capture under the active host session.
func (b *legacyBridge) screenshotToCaller(ctx context.Context, c *service.Request, uid uint32) (answered service.Reply) {
	args, ok := service.TypedArguments(c.Args).(*schema.ScreenshotArgs)
	if !ok {
		return observeError(wire.CodeUsage, "invalid screenshot arguments")
	}
	var path string
	if args.Path != nil {
		path = *args.Path
	}
	if path != "" && path != "-" && !filepath.IsAbs(path) {
		return observeError(wire.CodeUsage, "screenshot needs an absolute caller destination")
	}
	opts := ctrl.CaptureOptions{TimeoutMS: 5000}
	opts.Native = args.Native != nil && *args.Native
	if args.Scale != nil {
		if *args.Scale < 1 || *args.Scale > 3 {
			return observeError(wire.CodeUsage, "screenshot scale must be 1, 2 or 3")
		}
		opts.Scale = uint8(*args.Scale)
		opts.Native = true
	}
	if commitErr := c.Commit(); commitErr != nil {
		return observeError(wire.CodeDenied, "screenshot authorization changed")
	}
	session, err := hostfacts.OpenObservation(ctx, b.r.State, uid, model.DeviceID(c.Device), b.owners)
	if err != nil {
		return captureFailure(err)
	}
	if c.RunOwnerOnly && !c.Owns(session.Owner()) {
		return observeError(wire.CodeDenied, "the run is private to its owner")
	}
	started := time.Now()
	sample, err := session.CapturePNG(ctx, opts, args.Alpha != nil && *args.Alpha)
	if err != nil {
		return captureFailure(err)
	}
	png, valid := sample.Image.Value()
	if !valid {
		return captureFailure(errScreenshotArtifact)
	}
	if commitErr := c.Commit(); commitErr != nil {
		return observeError(wire.CodeDenied, "screenshot authorization changed")
	}
	if checkErr := session.Check(ctx); checkErr != nil {
		return captureFailure(checkErr)
	}
	callerDestination := path != "" && path != "-"
	if path == "" {
		saved, saveErr := session.SaveScreenshot(ctx, &sample)
		if saveErr != nil {
			return artifactFailure(c, true, saveErr)
		}
		path = saved
	} else if publishErr := b.publishScreenshot(ctx, c, path, &sample.Image); publishErr != nil {
		return artifactFailure(c, true, publishErr)
	}
	out := screenshotReply{
		OK: true, Command: "screenshot", Path: path, Width: png.Size().X, Height: png.Size().Y, PNGBytes: png.Source().Size,
	}
	if sample.Orientation != model.Portrait {
		out.Orientation = sample.Orientation
	}
	if opts.Native {
		out.Native = true
		out.Scale = sample.Receipt.Scale
		out.TotalMS = time.Since(started).Milliseconds()
	} else {
		out.SHA256 = hex.EncodeToString(sample.Receipt.SHA256[:])
	}
	data, err := json.Marshal(out)
	if err != nil {
		return captureFailure(err)
	}
	defer func() { answered.Row = data }() // the call log keeps what the CLI prints, a later failure too
	if c.Reply == wire.ReplyText && path != "-" && c.Output == wire.OutputHuman {
		var renderErr error
		if callerDestination {
			_, renderErr = fmt.Fprintf(c.Stdout, "✓ Saved %s\n", path)
		} else {
			_, renderErr = fmt.Fprintf(c.Stdout, "✓ Saved %s  (%dx%d)\n", path, out.Width, out.Height)
		}
		if renderErr != nil {
			return artifactFailure(c, true, renderErr)
		}
		return service.Reply{Started: true}
	}
	if c.Reply == wire.ReplyText && callerDestination {
		quoted, marshalErr := json.Marshal(path)
		if marshalErr != nil {
			return captureFailure(marshalErr)
		}
		if _, writeErr := fmt.Fprintf(c.Stdout, `{"ok": true, "cmd": "screenshot", "path": %s, "message": null}`+"\n", quoted); writeErr != nil {
			return artifactFailure(c, true, writeErr)
		}
		return service.Reply{Started: true}
	}
	if c.Reply == wire.ReplyText {
		dst := c.Stdout
		if path == "-" {
			dst = c.Stderr
		}
		if _, err := fmt.Fprintln(dst, string(data)); err != nil {
			return artifactFailure(c, true, err)
		}
		return service.Reply{Started: true}
	}
	return service.Reply{Started: true, Result: data}
}

func captureFailure(err error) service.Reply {
	var remote *ctrl.RemoteError
	_ = errors.As(err, &remote)
	var code string
	if remote != nil {
		code = remote.Code
	}
	var relaunch *hostfacts.RelaunchError
	stall := observerStall(remote)
	switch {
	case errors.Is(err, hostfacts.ErrNoControlSocket):
		return observeNext(wire.CodeEvidenceUnavailable, "nothing serves this device's observer socket (an older kit launched it, or its supervisor stopped)",
			"evidence-unavailable", "frostline relaunch   (restarts the app and keeps its data)")
	case errors.As(err, &relaunch) && relaunch.Abandoned:
		// The relaunch command ended without finishing and nothing will clear the record: say what to run.
		return observeNext(wire.CodeNoSession, "the device relaunch was abandoned; nothing is finishing it",
			"relaunch-abandoned", "frostline relaunch   (or frostline down)")
	case errors.As(err, &relaunch):
		return observeNext(wire.CodeNoSession, "the device is relaunching", "no-session", "frostline wait-stable   (then try again)")
	case errors.Is(err, hostfacts.ErrNoControlSession), code == "no-session":
		return observeError(wire.CodeNoSession, "no current device session")
	case errors.Is(err, ctrl.ErrStale), code == "stale-session", code == "stale":
		return observeError(wire.CodeStaleSession, "the device session changed while observing")
	case code == "timeout" && stall != nil:
		return observerStallOutcome(stall)
	case errors.Is(err, context.DeadlineExceeded), code == "timeout":
		return observeError(wire.CodeDeadline, "the observation timed out")
	case code == "busy":
		return observeError(wire.CodeBusy, "the resident is busy")
	case code == "device-failed":
		return observeError(wire.CodeDeviceFailure, "the resident could not observe the device")
	default:
		return service.FailCode(wire.CodeEvidenceUnavailable, "the resident could not supply checked evidence").WithText("why", evidenceWhy(err)).Outcome()
	}
}

const evidenceWhyMax = 200

// evidenceWhy says which step of a read failed, for the failure reply: the error chain as the wrapped messages spell it
// ("read resident tree: ..."), made printable and cut short, since its last words can come from the device. Without it every
// failed read of a different step looked the same (canary 5af290ea9: every native look, `evidence-unavailable`).
func evidenceWhy(err error) string {
	if err == nil {
		return ""
	}
	var why strings.Builder
	for _, r := range err.Error() {
		if why.Len() >= evidenceWhyMax {
			break
		}
		if r < ' ' || r > '~' {
			r = '?'
		}
		why.WriteRune(r)
	}
	return why.String()
}

// observeNext is observeError with the public error name and the command to run next, which the text and JSON replies show.
func observeNext(code wire.Code, message, name, next string) service.Reply {
	f := service.FailCode(code, message)
	f.Name, f.Next = name, next
	return f.Outcome()
}

// stallReport is the part of a resident's timeout answer a reply uses (soak 11-25): the state of the read, and the numbers
// the observer measured. Nothing in it is text from the guest: the state is one of three words and the numbers are bounded,
// and the reply's sentence is built here from them.
type stallReport struct {
	QueuedMS  *float64 `json:"queued_ms"`
	ReadState string   `json:"read_state"`
	WaitedMS  float64  `json:"waited_ms"`
}

// observerStall reads a timeout's data from the resident, or nil when it does not carry a usable report.
func observerStall(remote *ctrl.RemoteError) *stallReport {
	if remote == nil || len(remote.Data) == 0 {
		return nil
	}
	var report stallReport
	if json.Unmarshal(remote.Data, &report) != nil {
		return nil
	}
	bounded := func(v float64) bool { return !math.IsNaN(v) && !math.IsInf(v, 0) && v >= 0 && v <= 86_400_000 }
	switch report.ReadState {
	case "no-pickup", "queued", "blocked", "walking":
	default:
		return nil
	}
	if !bounded(report.WaitedMS) || report.QueuedMS != nil && !bounded(*report.QueuedMS) {
		return nil
	}
	return &report
}

// observerStallOutcome says why a read timed out: not picked up, not started by the app's main thread (busy or blocked), blocked
// (two reads in a row not started) or started and not finished. It never says the host is busy: nothing here measures that.
func observerStallOutcome(report *stallReport) service.Reply {
	if report == nil {
		return observeError(wire.CodeDeadline, "the observation timed out")
	}
	const relaunch = "if reads keep timing out, frostline relaunch restarts the app and keeps its data"
	waited := report.WaitedMS / 1000
	waitedMS := int64(math.Round(report.WaitedMS))
	fields := &service.Failure{Class: service.ClassTimeout, Code: wire.CodeDeadline}
	fields.WithText("read_state", report.ReadState).SetInt("waited_ms", waitedMS)
	var message string
	switch report.ReadState {
	case "no-pickup":
		message = fmt.Sprintf("the in-app observer did not pick the read up in %.1f s (it is not running)", waited)
		fields.Next = "frostline screenshot (to see the screen), then frostline relaunch (restarts the app, keeps its data)"
	case "blocked":
		message = "the app's main thread has not started this read or the one before it (blocked)"
		fields.Next = "frostline relaunch (restarts the app, keeps its data); retrying only helps if the app is busy rather than blocked"
	case "queued":
		message = fmt.Sprintf("the app's main thread has not started the read after %.1f s (busy or blocked)", waited)
		fields.Next = "retry in a moment (frostline status shows how busy the host is), or frostline wait-for LABEL --timeout 20, which waits longer; " + relaunch
	default:
		message = fmt.Sprintf("the app's main thread has not finished the read after %.1f s (busy or blocked)", waited)
		if report.QueuedMS != nil {
			queuedMS := int64(math.Round(*report.QueuedMS))
			fields.SetInt("queued_ms", queuedMS)
			message = fmt.Sprintf("the read started after %.1f s in the app's main-thread queue and has not finished after %.1f s (busy or blocked)", float64(queuedMS)/1000, waited)
		}
		fields.Next = "retry in a moment, or frostline ui-tree --compact to read less; " + relaunch
	}
	fields.Message = message
	return fields.Outcome()
}

func observeError(code wire.Code, message string) service.Reply {
	return service.FailCode(code, message).Outcome()
}

// renderObservationFailure keeps CLI failures visible to callers that consume
// stdout while preserving the typed exit for clients that read wire frames.
func renderObservationFailure(call *service.Request, outcome service.Reply) service.Reply { //nolint:gocritic // a reply is a value
	if outcome.Err == nil || call.Reply != wire.ReplyText {
		return outcome
	}
	f := service.FailureOf(call.Verb, outcome.Err)
	f.Human = func(m status.Marks) []string {
		lines := []string{m.Fail + " " + f.Message}
		if why := f.Text("why"); why != "" {
			lines = append(lines, "  Why:   "+why)
		}
		if f.Next != "" {
			lines = append(lines, "  Next:  "+f.Next)
		}
		return lines
	}
	f.Reply(call, status.ASCIIMarks)
	return outcome
}
