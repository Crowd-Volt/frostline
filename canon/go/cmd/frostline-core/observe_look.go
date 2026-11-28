package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/schema"
	"frostline/service"
)

type lookLabelReply struct {
	ChangedShare *observe.PyFloat `json:"changed_share,omitempty"`
	Changed      json.RawMessage  `json:"changed_vs_last,omitempty"`

	ImageReason string           `json:"image_reason,omitempty"`
	Next        string           `json:"next,omitempty"`
	Rows        *[]lookPublicRow `json:"rows,omitempty"`
	RowsTotal   *int             `json:"rows_total,omitempty"`
	ImageBounds *lookBounds      `json:"image_bounds,omitempty"`
	Blank       *observe.PyFloat `json:"blank_pct,omitempty"`
	*observe.LabelSummary
	HistoryKey  string `json:"_look_session,omitempty"`
	SHA256      string `json:"sha256,omitempty"`
	ContentHash string `json:"content_sha256,omitempty"`
	Colour      string `json:"dominant_colour,omitempty"`
	State       string `json:"state"`
	Command     string `json:"cmd"`
	Verdict     string `json:"verdict"`
	LabelsNote  string `json:"labels_note,omitempty"`
	// TreeNote and TreeNext say, in words, that the observer cut the tree read at its limits (soak 11-25, B18).
	TreeNote  string `json:"tree_note,omitempty"`
	TreeNext  string `json:"tree_next,omitempty"`
	Image     []byte `json:"image_b64,omitempty"`
	InlinePNG []byte `json:"png_b64,omitempty"`
	Presented []byte `json:"_presented,omitempty"`
	// URLSchemes and FixtureRoutes are what the running app advertises, as the Python look reports them.
	URLSchemes    []string `json:"url_schemes"`
	FixtureRoutes []string `json:"fixture_routes"`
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
	// TreeTruncated is true when the observer cut the tree read at its limits.
	TreeTruncated bool `json:"tree_truncated,omitempty"`
	// treeSkipped marks a look that did not read the tree (--labels 0): the label count is unknown, not zero.
	treeSkipped bool
}

// noteTreeCut says in the reply, in words, that the observer cut the tree read at its limits (soak 11-25, B18).
func (r *lookLabelReply) noteTreeCut(cut *observe.TreeCut) {
	if cut == nil {
		return
	}
	r.TreeTruncated = true
	r.TreeNote, r.TreeNext = cut.Words()
}

// lookLabels serves look from the resident control socket. When the device has none (ErrNoControlSocket: published by default,
// but absent for an opt-out, an older kit's device or a dead supervisor), it hands the call to legacy, the Python look, which
// reads the same evidence from the device's files.
func lookLabels(ctx context.Context, c *service.Call, state string, uid uint32, owners hostfacts.OwnerBook, history *lookHistory,
	legacy func(context.Context, *service.Call) service.Outcome) service.Outcome {
	args, ok := service.TypedArguments(c.Args).(*schema.LookArgs)
	if !ok {
		return observeError(wire.CodeUsage, "invalid look arguments", 2)
	}
	limit := 50
	opts := observe.LabelOptions{Limit: &limit}
	if args.Labels != nil {
		if *args.Labels < 0 {
			return observeError(wire.CodeUsage, "--labels takes a nonnegative count", 2)
		}
		limit = int(min(*args.Labels, 50_000))
	}
	if args.AllLabels != nil && *args.AllLabels {
		opts.Limit = nil
	}
	if args.Zoom != nil && lookFlag(args.Image) {
		return observeError(wire.CodeUsage, "choose one of --image and --zoom", 2)
	}
	if err := c.Commit(); err != nil {
		return observeError(wire.CodeDenied, "look authorization changed", 2)
	}
	started := time.Now()
	device, sessionErr := hostfacts.OpenObservation(ctx, state, uid, model.DeviceID(c.Device), owners)
	if sessionErr != nil {
		if legacy != nil && errors.Is(sessionErr, hostfacts.ErrNoControlSocket) {
			return legacy(ctx, c)
		}
		return captureFailure(sessionErr)
	}
	if c.RunOwnerOnly && !ownsDevice(&c.Principal, device.Owner()) {
		return observeError(wire.CodeDenied, "the run is private to its owner", 2)
	}
	var labels observe.LabelSummary
	var geometry model.Geometry
	var publicRows *[]lookPublicRow
	var generation uint64
	skippedTree := false
	switch {
	case args.Only != nil:
		if !ownsDevice(&c.Principal, device.Owner()) {
			return observeError(wire.CodeDenied, "only the run owner may publish input refs", 2)
		}
		rows, gen, scene, rowErr := device.PublishRefRows(ctx, *args.Only, c.Commit)
		if errors.Is(rowErr, observe.ErrRefTreeTooLarge) {
			return observeError(wire.CodeEvidenceUnavailable, observe.ErrRefTreeTooLarge.Error(), 21)
		}
		if rowErr != nil {
			return observeError(wire.CodeEvidenceUnavailable, "the resident could not publish checked screen refs", 21)
		}
		projected := projectRefRows(rows)
		publicRows, generation, geometry = &projected, gen, scene
	case lookReadsTree(args, opts.Limit):
		var treeErr error
		labels, geometry, treeErr = device.Labels(ctx, opts)
		if treeErr != nil {
			return captureFailure(treeErr)
		}
	default:
		// --labels 0 skips the tree read, as the Python look does: the screen is described by its pixels.
		var geometryErr error
		if geometry, geometryErr = device.DisplayGeometry(ctx); geometryErr != nil {
			return captureFailure(geometryErr)
		}
		skippedTree = true
	}
	width, height := geometry.Bounds(model.SpaceInterface)
	schemes, fixture := device.URLRoutes(ctx)
	out := lookLabelReply{URLSchemes: schemes, FixtureRoutes: fixture, State: "ready", Command: "look", Verdict: "ok",
		Width: width, Height: height, AppScale: device.AppScale(), Scale: 1, OK: true, Rows: publicRows, Generation: generation}
	if publicRows != nil {
		count := len(*publicRows)
		out.RowsTotal = &count
	} else if !skippedTree {
		out.LabelSummary = &labels
	}
	out.treeSkipped = skippedTree
	out.noteTreeCut(device.TreeCut())
	if geometry.Orientation != model.Portrait {
		out.Orientation = geometry.Orientation
	}
	if shown := len(labels.Labels); shown < labels.LabelCount {
		out.LabelsNote = fmt.Sprintf("%d of %d labels shown. Pass --all-labels to see all.", shown, labels.LabelCount)
	}
	if lookNeedsPixels(args, lookVisibleCount(&out)) || labels.SystemAlert != nil {
		if captureErr := addLookPixels(ctx, device, args, geometry.Orientation, &out); captureErr != nil {
			return captureFailure(captureErr)
		}
	}
	if args.Zoom != nil {
		if zoomErr := addLookZoom(ctx, device, *args.Zoom, geometry.Orientation, &out); zoomErr != nil {
			if errors.Is(zoomErr, errLookZoom) {
				return observeError(wire.CodeUsage, errLookZoom.Error(), 2)
			}
			return captureFailure(zoomErr)
		}
		if !lookFlag(args.BrokerFrame) && !lookFlag(args.PerceptionWire) {
			out.Image, out.InlinePNG = out.InlinePNG, nil
		}
	}
	if commitErr := c.Commit(); commitErr != nil {
		return observeError(wire.CodeDenied, "look authorization changed", 2)
	}
	if checkErr := device.Check(ctx); checkErr != nil {
		return observeError(wire.CodeStaleSession, "the device session changed during look", 3)
	}
	history.compare(c.Principal.UID, &out)
	out.Milliseconds = float64(time.Since(started).Microseconds()) / 1_000
	body, marshalErr := json.Marshal(out)
	if marshalErr != nil {
		return observeError(wire.CodeDeviceFailure, "could not encode look", 20)
	}
	c.LogResult = body
	if c.Reply == wire.ReplyText && c.Output == wire.OutputHuman {
		var page strings.Builder
		fmt.Fprintln(&page, "✓ Screen "+out.Verdict)
		if len(out.Image) > 0 || len(out.InlinePNG) > 0 {
			line := "  Inline image available with --json"
			if out.ImageReason != "" {
				line += " (" + out.ImageReason + ")"
			}
			fmt.Fprintln(&page, line)
		}
		for i := range labels.Labels {
			row := &labels.Labels[i]
			fmt.Fprintf(&page, "  %s  (%g,%g)\n", row.Label, row.X, row.Y)
		}
		if out.Rows != nil {
			for _, row := range *out.Rows {
				text := row.Description
				if row.Label != nil {
					text = strconv.Quote(*row.Label)
				}
				fmt.Fprintf(&page, "  %s [%s] %s (%g,%g)\n", row.Ref, row.Role, text, row.Center[0], row.Center[1])
			}
		}
		if out.LabelsNote != "" {
			fmt.Fprintln(&page, "  "+out.LabelsNote)
		}
		if out.TreeNote != "" {
			fmt.Fprintln(&page, "  "+out.TreeNote)
			fmt.Fprintln(&page, "  next: "+out.TreeNext)
		}
		if len(out.URLSchemes) > 0 {
			fmt.Fprintln(&page, "  URL schemes  "+strings.Join(out.URLSchemes, ", "))
			for _, route := range out.FixtureRoutes {
				fmt.Fprintln(&page, "  Fixture  "+route)
			}
		}
		if _, writeErr := fmt.Fprint(c.Stdout, page.String()); writeErr != nil {
			return observeError(wire.CodeDeviceFailure, "could not write look", 20)
		}
		return service.Outcome{Started: true}
	}
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return observeError(wire.CodeEvidenceUnavailable, "the look result exceeds the typed reply limit", 21)
		}
		return service.Outcome{Started: true, Result: body}
	}
	if _, writeErr := fmt.Fprintln(c.Stdout, string(body)); writeErr != nil {
		return observeError(wire.CodeDeviceFailure, "could not write look", 20)
	}
	return service.Outcome{Started: true}
}

type lookPublicRow struct {
	Label       *string `json:"label,omitempty"`
	Ref         string  `json:"ref"`
	Role        string  `json:"role"`
	Description string  `json:"desc,omitempty"`
	observe.RefTraits
	Center [2]observe.PyFloat `json:"c"`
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

// projectRefRows turns the published rows into the rows a caller sees. The rows
// carry the guest's strings unchanged, because the legacy resolver compares them
// exactly, so every row passes through Terminal before anything is printed or
// encoded: no escape sequence or control character leaves in a label, a
// description, a value or a placeholder.
func projectRefRows(rows []observe.RefRow) []lookPublicRow {
	projected := make([]lookPublicRow, 0, len(rows))
	for i := range rows {
		row := rows[i].Terminal()
		projected = append(projected, lookPublicRow{RefTraits: row.RefTraits, Ref: row.Ref, Role: row.Role, Label: row.Label,
			Center: [2]observe.PyFloat{observe.PyFloat(row.Center[0]), observe.PyFloat(row.Center[1])}, Description: row.Description})
	}
	return projected
}

// lookReadsTree reports whether a look reads the accessibility tree. A limit of
// zero skips the read unless a zoom needs the nodes.
func lookReadsTree(args *schema.LookArgs, limit *int) bool {
	return limit == nil || *limit != 0 || args.Zoom != nil
}

func lookNeedsPixels(args *schema.LookArgs, labels int) bool {
	return labels < 2 || args.Zoom != nil || lookFlag(args.Image) || lookFlag(args.InlinePng) || lookFlag(args.BrokerFrame)
}

func lookFlag(value *bool) bool { return value != nil && *value }

type lookCaptureSession interface {
	Capture(context.Context, ctrl.CaptureOptions) (ctrl.Capture, error)
	Orientation(context.Context) (model.Orientation, error)
	LookHistoryKey() string
}

func addLookPixels(ctx context.Context, session lookCaptureSession, args *schema.LookArgs,
	orient model.Orientation, out *lookLabelReply) error {
	capture, err := session.Capture(ctx, ctrl.CaptureOptions{TimeoutMS: 500})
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
		out.Next = "frostline wait-stable --timeout 20, then frostline doctor --last if it stays blank"
	}
	current, err := session.Orientation(ctx)
	if err != nil {
		return err
	}
	if current != orient {
		return ctrl.ErrStale
	}
	broker := lookFlag(args.PerceptionWire) || lookFlag(args.BrokerFrame)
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
	// The presented image is attached for a picture request, a sparse or alarmed screen, or a blank one.
	// A zoom takes the analysis above and its own crop, never the presented image.
	sparse := !out.treeSkipped && lookVisibleCount(out) < 2
	alert := out.LabelSummary != nil && out.SystemAlert != nil
	if !lookFlag(args.InlinePng) && (broker || args.Zoom != nil || !lookFlag(args.Image) && !sparse && !alert && out.Verdict != "blank") {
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
		out.Image = encoded
	}
	return nil
}
