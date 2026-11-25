package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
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
func (b *legacyBridge) screenshotToCaller(ctx context.Context, c *service.Call, uid uint32) service.Outcome {
	args, ok := service.TypedArguments(c.Args).(*schema.ScreenshotArgs)
	if !ok {
		return observeError(wire.CodeUsage, "invalid screenshot arguments", 2)
	}
	var path string
	if args.Path != nil {
		path = *args.Path
	}
	if path != "" && path != "-" && !filepath.IsAbs(path) {
		return observeError(wire.CodeUsage, "screenshot needs an absolute caller destination", 2)
	}
	opts := ctrl.CaptureOptions{TimeoutMS: 5000}
	opts.Native = args.Native != nil && *args.Native
	if args.Scale != nil {
		if *args.Scale < 1 || *args.Scale > 3 {
			return observeError(wire.CodeUsage, "screenshot scale must be 1, 2 or 3", 2)
		}
		opts.Scale = uint8(*args.Scale)
		opts.Native = true
	}
	if commitErr := c.Commit(); commitErr != nil {
		return observeError(wire.CodeDenied, "screenshot authorization changed", 2)
	}
	session, err := hostfacts.OpenObservation(ctx, b.r.State, uid, model.DeviceID(c.Device))
	if err != nil {
		return captureFailure(err)
	}
	if c.RunOwnerOnly && !ownsDevice(&c.Principal, session.Owner()) {
		return observeError(wire.CodeDenied, "the run is private to its owner", 2)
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
		return observeError(wire.CodeDenied, "screenshot authorization changed", 2)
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
		return service.Outcome{Started: true}
	}
	if c.Reply == wire.ReplyText && callerDestination {
		quoted, marshalErr := json.Marshal(path)
		if marshalErr != nil {
			return captureFailure(marshalErr)
		}
		if _, writeErr := fmt.Fprintf(c.Stdout, `{"ok": true, "cmd": "screenshot", "path": %s, "message": null}`+"\n", quoted); writeErr != nil {
			return artifactFailure(c, true, writeErr)
		}
		return service.Outcome{Started: true}
	}
	data, err := json.Marshal(out)
	if err != nil {
		return captureFailure(err)
	}
	if c.Reply == wire.ReplyText {
		dst := c.Stdout
		if path == "-" {
			dst = c.Stderr
		}
		if _, err := fmt.Fprintln(dst, string(data)); err != nil {
			return artifactFailure(c, true, err)
		}
		return service.Outcome{Started: true}
	}
	return service.Outcome{Started: true, Result: data}
}

func captureFailure(err error) service.Outcome {
	var remote *ctrl.RemoteError
	_ = errors.As(err, &remote)
	var code string
	if remote != nil {
		code = remote.Code
	}
	var relaunch *hostfacts.RelaunchError
	switch {
	case errors.As(err, &relaunch) && relaunch.Abandoned:
		// The relaunch command ended without finishing and nothing will clear the record: say what to run.
		return observeNext(wire.CodeNoSession, "the device relaunch was abandoned; nothing is finishing it", 3,
			"relaunch-abandoned", "frostline relaunch   (or frostline down)")
	case errors.As(err, &relaunch):
		return observeNext(wire.CodeNoSession, "the device is relaunching", 3, "no-session", "frostline wait-stable   (then try again)")
	case errors.Is(err, hostfacts.ErrNoControlSession), code == "no-session":
		return observeError(wire.CodeNoSession, "no current device session", 3)
	case errors.Is(err, ctrl.ErrStale), code == "stale-session", code == "stale":
		return observeError(wire.CodeStaleSession, "the device session changed while observing", 3)
	case errors.Is(err, context.DeadlineExceeded), code == "timeout":
		return observeError(wire.CodeDeadline, "the observation timed out", 5)
	case code == "busy":
		return observeError(wire.CodeBusy, "the resident is busy", 4)
	case code == "device-failed":
		return observeError(wire.CodeDeviceFailure, "the resident could not observe the device", 20)
	default:
		return observeError(wire.CodeEvidenceUnavailable, "the resident could not supply checked evidence", 21)
	}
}

// observeNext is observeError with the public error name and the command to run next, which the text and JSON replies show.
func observeNext(code wire.Code, message string, exit int, name, next string) service.Outcome {
	data, err := json.Marshal(struct {
		Error string `json:"error"`
		Next  string `json:"next"`
	}{name, next})
	if err != nil {
		data = nil
	}
	return service.Outcome{Code: exit, Err: &wire.Error{Code: code, Message: message, Effect: wire.EffectNone, Data: data}}
}

func observeError(code wire.Code, message string, exit int) service.Outcome {
	return service.Outcome{Code: exit, Err: &wire.Error{Code: code, Message: message, Effect: wire.EffectNone}}
}

// renderObservationFailure keeps CLI failures visible to callers that consume
// stdout while preserving the typed exit for clients that read wire frames.
func renderObservationFailure(call *service.Call, outcome service.Outcome) service.Outcome {
	if outcome.Err == nil || call.Reply != wire.ReplyText {
		return outcome
	}
	failure := string(outcome.Err.Code)
	switch outcome.Err.Code { //nolint:exhaustive // codes with different public spellings
	case wire.CodeStaleSession:
		failure = "stale-session"
	case wire.CodeDeadline:
		failure = "timeout"
	case wire.CodeDeviceFailure:
		failure = "device-failed"
	case wire.CodeEvidenceUnavailable:
		failure = "evidence-unavailable"
	case wire.CodeDenied:
		failure = "permission"
	}
	var detail struct {
		Error string `json:"error"`
		Next  string `json:"next"`
	}
	if len(outcome.Err.Data) != 0 && json.Unmarshal(outcome.Err.Data, &detail) == nil && detail.Error != "" {
		failure = detail.Error
	}
	if call.Output != wire.OutputJSON {
		_, _ = fmt.Fprintf(call.Stderr, "x %s\n", outcome.Err.Message)
		if detail.Next != "" {
			_, _ = fmt.Fprintf(call.Stderr, "  Next:  %s\n", detail.Next)
		}
		return outcome
	}
	_ = json.NewEncoder(call.Stdout).Encode(struct {
		Command wire.VerbName `json:"cmd"`
		Error   string        `json:"error"`
		Message string        `json:"message"`
		Next    string        `json:"next,omitempty"`
		OK      bool          `json:"ok"`
	}{Command: call.Verb, Error: failure, Message: outcome.Err.Message, Next: detail.Next})
	return outcome
}
