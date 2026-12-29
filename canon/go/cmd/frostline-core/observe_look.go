package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/render"
	"frostline/schema"
	"frostline/service"
	"frostline/service/services"
	observeverbs "frostline/service/verbs/observe"
	"frostline/service/webgl"
)

type lookLabelReply struct {
	ChangedShare *observe.PyFloat `json:"changed_share,omitempty"`
	Changed      json.RawMessage  `json:"changed_vs_last,omitempty"`

	Presented observeverbs.PresentedFrame `json:"_presented,omitempty"`

	ImageReason string `json:"image_reason,omitempty"`
	nextstep.Said
	Diff        *observe.LabelDiff   `json:"diff,omitempty"`
	DiffNote    string               `json:"diff_note,omitempty"`
	Rows        *[]observe.PublicRow `json:"rows,omitempty"`
	RowsTotal   *int                 `json:"rows_total,omitempty"`
	ImageBounds *lookBounds          `json:"image_bounds,omitempty"`
	Frame       *observeverbs.Now    `json:"frame,omitempty"`
	Blank       *observe.PyFloat     `json:"blank_pct,omitempty"`
	*observe.LabelSummary
	observeverbs.UnreadTree
	HistoryKey  string `json:"_look_session,omitempty"`
	SHA256      string `json:"sha256,omitempty"`
	ContentHash string `json:"content_sha256,omitempty"`
	Colour      string `json:"dominant_colour,omitempty"`
	State       string `json:"state"`
	Command     string `json:"cmd"`
	Verdict     string `json:"verdict"`
	LabelsNote  string `json:"labels_note,omitempty"`
	WebGLNote   string `json:"webgl_note,omitempty"`
	// Missing are the services of iOS that the app asked for and did not get, each in the first look that learns of it.
	Missing       []observe.MissingService `json:"services_missing,omitempty"`
	Image         []byte                   `json:"image_b64,omitempty"`
	InlinePNG     []byte                   `json:"png_b64,omitempty"`
	URLSchemes    []string                 `json:"url_schemes"`
	FixtureRoutes []string                 `json:"fixture_routes"`
	frame         lookFrame
	Generation    uint64 `json:"gen,omitempty"`

	Width        int64             `json:"w"`
	Height       int64             `json:"h"`
	Milliseconds float64           `json:"ms"`
	Orientation  model.Orientation `json:"orientation,omitempty"`
	Scale        uint8             `json:"scale"`
	ImageScale   uint8             `json:"image_scale,omitempty"`
	AppScale     uint8             `json:"app_scale"`
	Native       bool              `json:"native"`
	OK           bool              `json:"ok"`
	// treeSkipped marks a look that did not read the tree (--labels 0): the label count is unknown, not zero.
	treeSkipped bool
}

// lookLabels serves look from the device's resident control socket.
func lookLabels(ctx context.Context, c *service.Request, state string, uid uint32, owners hostfacts.StateBook,
	history *lookHistory, diffs *observe.LabelMemory, asked *webgl.Watch, missed *services.Watch) (answered service.Reply) {
	args, ok := service.TypedArguments(c.Args).(*schema.LookArgs)
	if !ok {
		return observeError(wire.CodeUsage, "invalid look arguments")
	}
	limit := 50
	opts := observe.LabelOptions{Limit: &limit}
	if args.Labels != nil {
		limit = int(min(*args.Labels, 50_000))
	}
	if args.AllLabels != nil && *args.AllLabels {
		opts.Limit = nil
	}
	if err := c.Commit(); err != nil {
		return observeError(wire.CodeDenied, "look authorization changed")
	}
	started := time.Now()
	device, sessionErr := hostfacts.OpenObservation(ctx, state, uid, model.DeviceID(c.Device), owners)
	if sessionErr != nil {
		return captureFailure(c.Device, sessionErr)
	}
	var labels observe.LabelSummary
	var geometry model.Geometry
	var publicRows *[]observe.PublicRow
	var generation uint64
	skippedTree := false
	frame := observeverbs.NowOf(ctx, c, device.Presented) // before the picture
	var pixels lookCaptureSession = device
	var early *earlyCapture
	if observeverbs.WantsPixels(args) {
		early = captureEarly(ctx, device)
		defer early.wait()
		pixels = early
	}
	switch {
	case args.Only != nil:
		rows, gen, scene, rowErr := device.PublishRefRows(ctx, *args.Only, c.Commit)
		if errors.Is(rowErr, observe.ErrRefTreeTooLarge) {
			return observeError(wire.CodeEvidenceUnavailable, observe.ErrRefTreeTooLarge.Error())
		}
		if rowErr != nil {
			return observeError(wire.CodeEvidenceUnavailable, "the resident could not publish checked screen refs")
		}
		projected := observe.ProjectRefRows(rows)
		publicRows, generation, geometry = &projected, gen, scene
		// one shape: labels has the same entries (no refs), so a script reading labels always meets them
		var treeErr error
		if labels, _, treeErr = device.Labels(ctx, observe.LabelOptions{}); treeErr != nil {
			return captureFailure(c.Device, treeErr)
		}
		labels.KeepRoles(*args.Only, opts.Limit)
	case observeverbs.ReadsTree(args, opts.Limit):
		var treeErr error
		labels, geometry, treeErr = device.Labels(ctx, opts)
		if treeErr != nil {
			return captureFailure(c.Device, treeErr)
		}
	default:
		var geometryErr error
		if geometry, geometryErr = device.DisplayGeometry(ctx); geometryErr != nil {
			return captureFailure(c.Device, geometryErr)
		}
		skippedTree = true
	}
	if early != nil && early.turned(geometry.Orientation) {
		return captureFailure(c.Device, ctrl.ErrStale)
	}
	width, height := geometry.Bounds(model.SpaceInterface)
	schemes, fixture := device.URLRoutes(ctx)
	out := lookLabelReply{URLSchemes: schemes, FixtureRoutes: fixture, State: "ready", Command: "look", Verdict: "ok",
		Width: width, Height: height, AppScale: device.AppScale(), Scale: 1, OK: true, Rows: publicRows, Generation: generation, Frame: frame}
	if publicRows != nil {
		count := len(*publicRows)
		out.RowsTotal = &count
	}
	if !skippedTree {
		out.LabelSummary = &labels
	}
	out.treeSkipped = skippedTree
	out.UnreadTree = observeverbs.UnreadOf(device.TreeCut(), c.Device)
	if geometry.Orientation != model.Portrait {
		out.Orientation = geometry.Orientation
	}
	if shown := len(labels.Labels); shown < labels.LabelCount {
		out.LabelsNote = fmt.Sprintf("%d of %d labels shown. Pass --all-labels to see all.", shown, labels.LabelCount)
	}
	out.Said = observeverbs.AnswerSheet(labels.SystemSheet, c.Device)
	if note := observe.NoiseNote(labels.Hidden); note != "" {
		out.LabelsNote = strings.TrimSpace(out.LabelsNote + " " + note)
	}
	if observeverbs.NeedsPixels(args, lookVisibleCount(&out)) || labels.SystemAlert != nil {
		if captureErr := addLookPixels(ctx, pixels, args, geometry.Orientation, c.Device, &out); captureErr != nil {
			return captureFailure(c.Device, captureErr)
		}
	}
	if renderErr := addLookRender(ctx, device, args, geometry.Orientation, &out); renderErr != nil {
		if errors.Is(renderErr, errLookZoom) {
			return observeError(wire.CodeUsage, renderErr.Error())
		}
		return captureFailure(c.Device, renderErr)
	}
	if commitErr := c.Commit(); commitErr != nil {
		return observeError(wire.CodeDenied, "look authorization changed")
	}
	if checkErr := device.Check(ctx); checkErr != nil {
		return observeError(wire.CodeStaleSession, "the device session changed during look")
	}
	history.compare(c.Principal.UID, &out)
	if lookFlag(args.Diff) && !skippedTree {
		if out.Diff = diffs.Diff(fmt.Sprint(c.Principal.UID, device.LookHistoryKey()), labels.Labels); out.Diff == nil {
			out.DiffNote = "no earlier look in this session: this look is the baseline"
		}
	}
	out.WebGLNote = asked.Note(ctx, string(c.Device))
	out.Missing = missed.Learned(ctx, string(c.Device))
	out.Milliseconds = float64(time.Since(started).Microseconds()) / 1_000
	body, marshalErr := json.Marshal(out)
	if marshalErr != nil {
		return observeError(wire.CodeDeviceFailure, "could not encode look")
	}
	defer func() { answered.Row = body }() // the call log keeps what the CLI prints, a later failure too
	if c.Reply == wire.ReplyText && c.Output == wire.OutputHuman {
		if writeErr := render.Look(c.Stdout, body); writeErr != nil {
			return observeError(wire.CodeDeviceFailure, "could not write look")
		}
		return service.Reply{Started: true}
	}
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return observeError(wire.CodeEvidenceUnavailable, "the look result exceeds the typed reply limit")
		}
		return service.Reply{Started: true, Result: body}
	}
	if _, writeErr := fmt.Fprintln(c.Stdout, string(body)); writeErr != nil {
		return observeError(wire.CodeDeviceFailure, "could not write look")
	}
	return service.Reply{Started: true}
}

func lookVisibleCount(out *lookLabelReply) int {
	if out.RowsTotal != nil {
		return *out.RowsTotal
	}
	if out.LabelSummary != nil {
		return out.LabelCount
	}
	return 0
}

// lookReadsTree reports whether a look reads the accessibility tree. A limit of
// zero skips the read unless a zoom needs the nodes.
func lookFlag(value *bool) bool { return value != nil && *value }

type lookCaptureSession interface {
	Capture(context.Context, ctrl.CaptureOptions) (ctrl.Capture, error)
	Orientation(context.Context) (model.Orientation, error)
	LookHistoryKey() string
}

func addLookPixels(ctx context.Context, session lookCaptureSession, args *schema.LookArgs,
	orient model.Orientation, device wire.DeviceID, out *lookLabelReply) error {
	capture, err := session.Capture(ctx, lookCaptureOptions())
	if err != nil {
		return err
	}
	frame, ok := capture.Pixels.Value()
	if !ok {
		return guest.ErrInvalidPixels
	}
	raw, err := io.ReadAll(frame.Reader())
	if err != nil {
		return fmt.Errorf("read checked look pixels: %w", err)
	}
	size := frame.Size()
	summary, err := observe.SummarizePixels(raw, size.X, size.Y, min(100, size.Y-1))
	if err != nil {
		return err
	}
	out.SHA256, out.ContentHash, out.Colour = summary.SHA256, summary.ContentSHA256, summary.DominantColour
	blank := observe.PyFloat(summary.BlankPercent)
	out.Blank = &blank
	if summary.BlankPercent >= 99.5 && lookVisibleCount(out) == 0 {
		out.Verdict = "blank"
		out.Said = observeverbs.StaysBlank(device)
	}
	current, err := session.Orientation(ctx)
	if err != nil {
		return err
	}
	if current != orient {
		return ctrl.ErrStale
	}
	broker := lookFlag(args.BrokerFrame)
	if broker && lookFlag(args.RememberFrame) {
		if orient != model.Portrait {
			upright, copyErr := guest.CopyUprightPixels(&capture.Pixels, orient)
			if copyErr != nil {
				return copyErr
			}
			raw = upright.Pix
		}
		out.Presented, out.HistoryKey = raw, session.LookHistoryKey()
	}
	if !broker && len(raw) <= 4<<20 {
		if orient != model.Portrait {
			upright, copyErr := guest.CopyUprightPixels(&capture.Pixels, orient)
			if copyErr != nil {
				return copyErr
			}
			raw, size = upright.Pix, upright.Bounds().Size()
		}
		out.frame = lookFrame{key: session.LookHistoryKey(), pixels: raw, size: size}
	}
	// The presented image goes with a picture request, a sparse, alarmed or blank screen.
	// A zoom takes the analysis above and its own crop, never this image.
	sparse := !out.treeSkipped && lookVisibleCount(out) < 2
	alert := out.LabelSummary != nil && out.SystemAlert != nil
	if observeverbs.AsksNative(args) || // rendered later
		!lookFlag(args.InlinePng) && (broker || args.Zoom != nil || !lookFlag(args.Image) && !sparse && !alert && out.Verdict != "blank") {
		return nil
	}
	png, err := guest.EncodeUprightCapturePNG(ctx, &capture.Pixels, capture.Receipt.CapturedAt, false, orient)
	if err != nil {
		return err
	}
	checked, ok := png.Value()
	if !ok {
		return guest.ErrInvalidPixels
	}
	encoded, err := io.ReadAll(checked.Reader())
	if err != nil {
		return fmt.Errorf("read checked look PNG: %w", err)
	}
	dims := checked.Size()
	out.Width, out.Height = int64(dims.X), int64(dims.Y)
	if lookFlag(args.InlinePng) {
		out.InlinePNG = encoded
	} else if !broker {
		out.Image = encoded
	}
	if !broker {
		switch {
		case out.LabelSummary != nil && out.SystemAlert != nil:
			out.ImageReason = "system-alert"
		case out.Verdict == "blank":
			out.ImageReason = "blank"
		case sparse && !lookFlag(args.Image):
			out.ImageReason = "sparse-tree"
		}
	}
	return nil
}
