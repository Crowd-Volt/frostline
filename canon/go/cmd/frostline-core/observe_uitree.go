package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest/validated"
	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/schema"
	"frostline/service"
)

// ui-tree prints the whole screen's tree: the resident's nodes with the view services' above them (the same read look
// takes), each node as the observer wrote it, and the counts and limits the observer reported with it. The nodes keep
// every field the observer sent; a hosted node adds where it comes from and the alert's nodes are the topmost.

const maxTreeHistory = 16

type treeHistoryKey struct {
	session string
	uid     uint32
}

// treeHistory is the last tree each caller read of each session, the baseline of the next --diff.
type treeHistory struct {
	last  map[treeHistoryKey][]observe.Node
	order []treeHistoryKey
	mu    sync.Mutex
}

// swap keeps nodes as the baseline of the next read and returns the previous one.
func (h *treeHistory) swap(key treeHistoryKey, nodes []observe.Node) ([]observe.Node, bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.last == nil {
		h.last = make(map[treeHistoryKey][]observe.Node)
	}
	previous, found := h.last[key]
	if !found {
		if len(h.order) == maxTreeHistory {
			delete(h.last, h.order[0])
			h.order = h.order[1:]
		}
		h.order = append(h.order, key)
	}
	h.last[key] = nodes
	return previous, found
}

// optionalTreeKeys are the observer's own counts and limits ui-tree repeats when they are there.
var optionalTreeKeys = []string{"ax_ms", "ax_skipped", "ax_budget_hit", "ax_slow", "ax_banded", "ax_band_skipped", "ax_band_fallback",
	"system_alert", "hosted", "hosted_placed", "hosted_occlusion", "hit_ms", "unhittable", "cap_nodes", "cap_visited",
	"frontmost_nodes", "pruned"}

// uiTreeRead serves ui-tree from the device's resident control socket.
func uiTreeRead(ctx context.Context, c *service.Call, state string, uid uint32, owners hostfacts.StateBook,
	history *treeHistory) service.Outcome {
	args, ok := service.TypedArguments(c.Args).(*schema.UiTreeArgs)
	if !ok {
		return observeError(wire.CodeUsage, "invalid ui-tree arguments", 2)
	}
	if err := c.Commit(); err != nil {
		return observeError(wire.CodeDenied, "ui-tree authorization changed", 2)
	}
	started := time.Now()
	device, sessionErr := hostfacts.OpenObservation(ctx, state, uid, model.DeviceID(c.Device), owners)
	if sessionErr != nil {
		return captureFailure(sessionErr)
	}
	if c.RunOwnerOnly && !ownsDevice(&c.Principal, device.Owner()) {
		return observeError(wire.CodeDenied, "the run is private to its owner", 2)
	}
	orientation, err := device.Orientation(ctx)
	if err != nil {
		return captureFailure(err)
	}
	tree, err := device.FullTree(ctx, lookFlag(args.All), lookFlag(args.Hit))
	if err != nil {
		return captureFailure(err)
	}
	if current, orientErr := device.Orientation(ctx); orientErr != nil || current != orientation {
		return captureFailure(ctrl.ErrStale)
	}
	geometry := device.Geometry()
	geometry.Orientation = orientation
	report := device.Completed()
	reply, nodes := uiTreeReply(&tree, geometry, &report, orientation)
	if cut := tree.Cut(); cut != nil {
		note, next := cut.Words()
		reply["truncated_note"], reply["truncated_next"] = quoted(note), quoted(next)
	}
	if lookFlag(args.Text) {
		return uiTreeText(c, nodes, reply)
	}
	key := treeHistoryKey{uid: c.Principal.UID, session: device.LookHistoryKey()}
	previous, hadPrevious := history.swap(key, nodes)
	var listed []observe.Node
	switch {
	case lookFlag(args.Diff) && hadPrevious:
		reply["diff"] = marshalOrNull(observe.Diff(previous, nodes))
		reply["nodes_total"] = marshalOrNull(len(nodes))
	case lookFlag(args.Diff):
		reply["diff"] = json.RawMessage("null")
		reply["note"] = quoted("no earlier ui-tree read in this session: this read is the baseline (all nodes below)")
		fallthrough
	default:
		reply["nodes"], listed = uiTreeNodes(nodes, orientation, lookFlag(args.Compact))
	}
	if commitErr := c.Commit(); commitErr != nil {
		return observeError(wire.CodeDenied, "ui-tree authorization changed", 2)
	}
	if checkErr := device.Check(ctx); checkErr != nil {
		return observeError(wire.CodeStaleSession, "the device session changed during ui-tree", 3)
	}
	reply["ms"] = marshalOrNull(float64(time.Since(started).Microseconds()) / 1_000)
	body, marshalErr := json.Marshal(reply)
	if marshalErr != nil {
		return observeError(wire.CodeDeviceFailure, "could not encode ui-tree", 20)
	}
	c.LogResult = body
	switch {
	case c.Reply == wire.ReplyText && c.Output == wire.OutputHuman:
		return uiTreeText(c, listed, reply)
	case c.Reply == wire.ReplyTyped:
		if len(body) > wire.MaxFrame-4096 {
			return observeError(wire.CodeEvidenceUnavailable, "the ui-tree result exceeds the typed reply limit", 21)
		}
		return service.Outcome{Started: true, Result: body}
	}
	if _, writeErr := fmt.Fprintln(c.Stdout, string(body)); writeErr != nil {
		return observeError(wire.CodeDeviceFailure, "could not write ui-tree", 20)
	}
	return service.Outcome{Started: true}
}

// uiTreeText writes the readable rows (--text, or a terminal).
func uiTreeText(c *service.Call, nodes []observe.Node, reply map[string]json.RawMessage) service.Outcome {
	var note, next string
	_ = json.Unmarshal(reply["truncated_note"], &note)
	_ = json.Unmarshal(reply["truncated_next"], &next)
	if _, err := fmt.Fprintln(c.Stdout, strings.Join(observe.Rows(nodes, note, next), "\n")); err != nil {
		return observeError(wire.CodeDeviceFailure, "could not write ui-tree", 20)
	}
	return service.Outcome{Started: true}
}

// uiTreeReply is the reply without its nodes, and the nodes in interface points.
func uiTreeReply(tree *validated.Tree, geometry model.Geometry, report *observe.Report, orientation model.Orientation) (map[string]json.RawMessage, []observe.Node) {
	resident := map[string]json.RawMessage{}
	_ = json.Unmarshal(tree.Reply(), &resident)
	nodes := tree.Nodes()
	reply := map[string]json.RawMessage{"ok": json.RawMessage("true"), "cmd": quoted("ui-tree"), "count": marshalOrNull(len(nodes))}
	for _, key := range []string{"visited", "run_ms", "queued_ms", "truncated", "windows"} {
		reply[key] = nullIfAbsent(resident[key])
	}
	for _, key := range optionalTreeKeys {
		if raw := resident[key]; len(raw) != 0 && string(raw) != "null" {
			reply[key] = raw
		}
	}
	addComposed(reply, tree, report, orientation)
	width, height := geometry.Bounds(model.SpaceInterface)
	reply["screen"] = marshalOrNull([2]int64{width, height})
	if scrollers := resident["scrollers"]; len(scrollers) != 0 && string(scrollers) != "null" && string(scrollers) != "[]" {
		reply["scrollers"] = scrollersToInterface(scrollers, &geometry, orientation)
	}
	if orientation != model.Portrait {
		reply["orientation"] = marshalOrNull(uint8(orientation))
		reply["windows"] = windowsToInterface(reply["windows"], &geometry, orientation)
		nodes = toInterfaceNodes(nodes, &geometry, orientation)
	}
	return reply, nodes
}

// addComposed adds what the full read added to the app's tree: the hosted processes, where they were placed, what the app covers
// of them, and the system alert.
func addComposed(reply map[string]json.RawMessage, tree *validated.Tree, report *observe.Report, orientation model.Orientation) {
	if len(report.Hosted) != 0 {
		hosted := make([]map[string]any, 0, len(report.Hosted))
		for i := range report.Hosted {
			h := &report.Hosted[i]
			hosted = append(hosted, map[string]any{"process": h.Process, "pid": h.PID, "nodes": h.Nodes, "run_ms": h.RunMS})
		}
		reply["hosted"] = marshalOrNull(hosted)
		switch {
		case report.PlaceFailed:
			reply["hosted_placed"] = marshalOrNull(map[string]string{"skipped": "no answer"})
		case len(report.Placed) != 0:
			placed := make([]map[string]any, 0, len(report.Placed))
			for _, p := range report.Placed {
				placed = append(placed, map[string]any{"pid": p.PID, "window": p.Window, "ctx": p.Ctx, "dx": observe.PyFloat(p.DX), "dy": observe.PyFloat(p.DY)})
			}
			reply["hosted_placed"] = marshalOrNull(placed)
		case report.Unmatched != 0:
			reply["hosted_placed"] = marshalOrNull(map[string]int{"unmatched": report.Unmatched})
		}
		switch {
		case report.OcclusionFailed:
			reply["hosted_occlusion"] = marshalOrNull(map[string]string{"skipped": "no answer"})
		case report.OcclusionNoRead:
			reply["hosted_occlusion"] = marshalOrNull(map[string]string{"skipped": "the app shows no remote view"})
		case report.Checked != 0:
			reply["hosted_occlusion"] = marshalOrNull(map[string]any{"checked": report.Checked, "occluded": report.Occluded,
				"remote_views": observe.PyFloat(report.RemoteViews), "orientation": uint8(orientation)})
		}
	}
	if alert := tree.SystemAlert(); alert != nil && report.AlertAdded {
		reply["system_alert"] = marshalOrNull(alert)
	}
}

// uiTreeNodes is the node list as printed: every node as the observer wrote it, or the short rows in reading order. The
// second value is what a readable page lists.
func uiTreeNodes(nodes []observe.Node, orientation model.Orientation, compact bool) (json.RawMessage, []observe.Node) {
	if compact {
		rows := observe.Compact(nodes)
		observe.SortCompact(rows)
		visible := true
		listed := make([]observe.Node, len(rows))
		for i := range rows {
			listed[i] = observe.Node{Label: rows[i].Label, Center: rows[i].C, Button: rows[i].Button, Visible: &visible}
		}
		return marshalOrNull(rows), listed
	}
	turned := orientation != model.Portrait
	var out bytes.Buffer
	out.WriteByte('[')
	for i := range nodes {
		if i != 0 {
			out.WriteByte(',')
		}
		out.Write(nodeRecord(&nodes[i], turned))
	}
	out.WriteByte(']')
	return out.Bytes(), nodes
}

// nodeRecord is one node as the observer wrote it. A node that nothing changed is its own bytes; a hosted node adds where
// it comes from and where it was placed, a turned screen moves every frame and centre, and the alert's nodes are ours.
func nodeRecord(n *observe.Node, turned bool) json.RawMessage {
	if len(n.Raw) == 0 {
		return marshalOrNull(map[string]any{"i": n.ID, "p": n.Parent, "d": n.Depth, "cls": n.Class, "synthetic": n.Synthetic, "label": n.Label,
			"f": n.Frame, "c": n.Center, "vis": true, "button": n.Button})
	}
	if n.Synthetic == "" && !turned {
		return n.Raw
	}
	fields := map[string]json.RawMessage{}
	if json.Unmarshal(n.Raw, &fields) != nil {
		return n.Raw
	}
	if len(n.Frame) == 4 {
		fields["f"] = marshalOrNull(n.Frame)
	}
	if len(n.Center) == 2 {
		fields["c"] = marshalOrNull(n.Center)
	}
	if n.Synthetic == "hosted" {
		fields["i"], fields["p"] = marshalOrNull(n.ID), marshalOrNull(n.Parent)
		fields["synthetic"], fields["process"], fields["pid"] = quoted(n.Synthetic), quoted(n.Process), marshalOrNull(n.PID)
		if n.HostedIndex != nil {
			fields["hi"] = marshalOrNull(*n.HostedIndex)
		}
		if n.OccludedBy != "" {
			fields["vis"], fields["occluded"] = json.RawMessage("false"), quoted(n.OccludedBy)
		}
	}
	return marshalOrNull(fields)
}

// toInterfaceNodes returns the nodes with their frames and centres in interface points.
func toInterfaceNodes(nodes []observe.Node, geometry *model.Geometry, orientation model.Orientation) []observe.Node {
	out := slices.Clone(nodes)
	for i := range out {
		n := &out[i]
		if len(n.Frame) == 4 {
			box := geometry.InterfaceBox(orientation, n.Frame[0], n.Frame[1], n.Frame[2], n.Frame[3])
			n.Frame = box[:]
		}
		if len(n.Center) == 2 {
			x, y := geometry.InterfacePoint(orientation, n.Center[0], n.Center[1])
			n.Center = []float64{x, y}
		}
	}
	return out
}

// windowsToInterface turns each window's frame into interface points; a list with none to turn stays as it was.
func windowsToInterface(raw json.RawMessage, geometry *model.Geometry, orientation model.Orientation) json.RawMessage {
	var windows []json.RawMessage
	if json.Unmarshal(raw, &windows) != nil || len(windows) == 0 {
		return nullIfAbsent(raw)
	}
	for i := range windows {
		var window map[string]json.RawMessage
		var frame []float64
		if json.Unmarshal(windows[i], &window) != nil || window == nil || json.Unmarshal(window["f"], &frame) != nil || len(frame) < 4 {
			continue
		}
		box := geometry.InterfaceBox(orientation, frame[0], frame[1], frame[2], frame[3])
		window["f"] = marshalOrNull(box)
		windows[i] = marshalOrNull(window)
	}
	return marshalOrNull(windows)
}

// scrollersToInterface turns each scroller's frame and the direction its content offset grows into interface points.
func scrollersToInterface(raw json.RawMessage, display *model.Geometry, orientation model.Orientation) json.RawMessage {
	if orientation == model.Portrait {
		return raw
	}
	var scrollers []map[string]json.RawMessage
	if json.Unmarshal(raw, &scrollers) != nil {
		return raw
	}
	origin := model.Geometry{} // a direction is a difference of two points, so the display's size cancels
	for _, scroller := range scrollers {
		var frame []float64
		if json.Unmarshal(scroller["f"], &frame) == nil && len(frame) >= 4 {
			scroller["f"] = marshalOrNull(display.InterfaceBox(orientation, frame[0], frame[1], frame[2], frame[3]))
		}
		var axes []map[string]json.RawMessage
		_ = json.Unmarshal(scroller["axes"], &axes)
		turned := make([]map[string]json.RawMessage, 0, len(axes))
		for _, axis := range axes {
			var d []float64
			if json.Unmarshal(axis["d"], &d) == nil && len(d) >= 2 {
				dx, dy := origin.InterfacePoint(orientation, d[0], d[1])
				ox, oy := origin.InterfacePoint(orientation, 0, 0)
				axis["d"] = marshalOrNull([2]observe.PyFloat{observe.PyFloat(observe.Round(dx-ox, 3)), observe.PyFloat(observe.Round(dy-oy, 3))})
			}
			turned = append(turned, axis)
		}
		scroller["axes"] = marshalOrNull(turned)
	}
	return marshalOrNull(scrollers)
}

func quoted(s string) json.RawMessage { return marshalOrNull(s) }

func nullIfAbsent(raw json.RawMessage) json.RawMessage {
	if len(raw) == 0 {
		return json.RawMessage("null")
	}
	return raw
}

func marshalOrNull(v any) json.RawMessage {
	raw, err := json.Marshal(v)
	if err != nil {
		return json.RawMessage("null")
	}
	return raw
}
