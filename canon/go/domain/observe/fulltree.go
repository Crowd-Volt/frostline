package observe

import (
	"encoding/json"
	"math"
	"slices"
	"strconv"
)

// The full tree is what the resident's own tree read lacks (Python's get_tree): the trees of the view-service processes
// that draw above the app (share sheets, a Safari view controller, pickers), placed where the app hosts them and marked
// where the app covers them, and the system alert DisplayHost draws outside the app. Everything here is pure: the reads
// that feed it are the adapters', passed in as Parts.

// Window is a window a tree reply lists: its frame in display points and the id of the remote layer context it draws.
type Window struct {
	Frame []float64 `json:"f"`
	Ctx   int64     `json:"ctx"`
}

// HostedTree is the tree one hosted view-service process answered.
type HostedTree struct {
	RunMS   *float64
	Cut     *TreeCut // what of it is not here
	Process string
	Nodes   []Node
	Windows []Window
	PID     int
}

// RemoteHost is where the app hosts one remote layer context, in display points.
type RemoteHost struct {
	Frame []float64 `json:"f"`
	Ctx   int64     `json:"ctx"`
}

// HitAnswer is the app's answer to a hit test of points: for each point whether app content is topmost there
// (0 = no: the point belongs to a remote view) and how many remote views the app shows.
type HitAnswer struct {
	Answers     []float64
	RemoteViews float64
}

// AlertButton is one button of the system alert.
type AlertButton struct {
	Title string    `json:"title"`
	Frame []float64 `json:"frame"`
}

// AlertFile is the visible system alert DisplayHost wrote (permission prompts and the like).
type AlertFile struct {
	Title        string
	Message      string
	Platter      []float64
	MessageFrame []float64
	Buttons      []AlertButton
	Serial       uint64
}

// Point is a place on the display in display points.
type Point struct{ X, Y float64 }

// Parts are the reads that complete the app's tree. Hosts and Hit are asked only when their answer is needed, and an
// error from either leaves the nodes as they were (a failed read never fails the tree).
type Parts struct {
	Hosts   func() ([]RemoteHost, error)
	Hit     func(points []Point) (HitAnswer, error)
	Alert   *AlertFile
	Sheet   *SystemSheet
	Windows []Window
	Hosted  []HostedTree
}

// HostedInfo says what one hosted process added.
type HostedInfo struct {
	RunMS   *float64
	Process string
	PID     int
	Nodes   int
}

// Placement is how far one hosted window's nodes were moved.
type Placement struct {
	Ctx    int64
	DX, DY float64
	PID    int
	Window int
}

// Report says what Compose did, for a caller that shows it (ui-tree) and for the tests.
type Report struct {
	// Placed is nil when no hosted window needed placing; Unmatched counts the windows the app did not host.
	Placed    []Placement
	Hosted    []HostedInfo
	Unmatched int
	Checked   int
	Occluded  int
	// NotShown counts the keyboard nodes marked not visible because the app shows no remote view.
	NotShown        int
	PlaceFailed     bool
	OcclusionFailed bool
	OcclusionNoRead bool
	// AlertAdded says a system alert's nodes were appended.
	AlertAdded bool
	// RemoteViews is how many remote views the app said it shows when the occlusion read ran.
	RemoteViews float64
}

// OcclusionReply is the reply's hosted_occlusion as JSON, as Python's get_tree writes it, or nil when no occlusion read
// was asked.
func (r *Report) OcclusionReply(orientation uint8) json.RawMessage {
	var reply map[string]any
	switch {
	case r.OcclusionFailed:
		reply = map[string]any{"skipped": "no answer"}
	case r.OcclusionNoRead && r.NotShown != 0:
		reply = map[string]any{"skipped": "the app shows no remote view", "not_shown": r.NotShown}
	case r.OcclusionNoRead:
		reply = map[string]any{"skipped": "the app shows no remote view"}
	case r.Checked != 0:
		reply = map[string]any{"checked": r.Checked, "occluded": r.Occluded, "remote_views": PyFloat(r.RemoteViews), "orientation": orientation}
	default:
		return nil
	}
	raw, err := json.Marshal(reply)
	if err != nil {
		return nil
	}
	return raw
}

// maxHitPoints is how many distinct centres one hit test carries.
const maxHitPoints = 400

// Compose adds the hosted trees (after the app's nodes, topmost last), places them, marks the ones the app covers and
// appends the system alert's nodes. nodes is not changed; the result is a new slice (and new nodes where a node moved).
func Compose(nodes []Node, parts *Parts) ([]Node, Report) {
	var report Report
	out := slices.Clone(nodes)
	for i := range parts.Hosted {
		hosted := &parts.Hosted[i]
		if len(hosted.Nodes) == 0 {
			continue // it only says what is missing (Cut)
		}
		base := len(out)
		for j := range hosted.Nodes {
			n := hosted.Nodes[j]
			hi := int(n.ID)
			n.HostedIndex = &hi
			n.ID = NodeID(base + hi) //nolint:gosec // node indexes are bounded by the tree limit
			if n.Parent >= 0 {
				n.Parent = NodeID(base) + n.Parent //nolint:gosec // bounded by the tree limit
			} else {
				n.Parent = -1
			}
			n.Synthetic, n.Process, n.PID = "hosted", hosted.Process, int32(hosted.PID) //nolint:gosec // a process id
			out = append(out, n)
		}
		report.Hosted = append(report.Hosted, HostedInfo{Process: hosted.Process, PID: hosted.PID, Nodes: len(hosted.Nodes), RunMS: hosted.RunMS})
	}
	if len(report.Hosted) != 0 {
		report.place(out, parts)
		report.occlude(out, parts)
	}
	report.AlertAdded = parts.Alert != nil
	return appendAlert(out, parts.Alert), report
}

// place moves the nodes of a hosted window that is smaller than the display by where the app hosts its remote layer: a
// remote view controller's window (a custom keyboard) is the size of the app's remote view and starts at (0,0) in its own
// process, so its nodes are relative to it. Screen-sized scene windows (sheets, pickers) are left as they are.
func (r *Report) place(nodes []Node, parts *Parts) {
	var displayW, displayH float64
	for i := range parts.Windows {
		if f := parts.Windows[i].Frame; len(f) == 4 {
			displayW, displayH = max(displayW, f[2]), max(displayH, f[3])
		}
	}
	type key struct{ pid, window int }
	type small struct {
		frame []float64
		ctx   int64
		key   key
	}
	var wanted []small
	for i := range parts.Hosted {
		for k, w := range parts.Hosted[i].Windows {
			if w.Ctx != 0 && len(w.Frame) == 4 && (w.Frame[2] < displayW-0.5 || w.Frame[3] < displayH-0.5) {
				wanted = append(wanted, small{key: key{parts.Hosted[i].PID, k}, ctx: w.Ctx, frame: w.Frame})
			}
		}
	}
	if len(wanted) == 0 || parts.Hosts == nil {
		return
	}
	answer, err := parts.Hosts()
	if err != nil {
		r.PlaceFailed = true
		return
	}
	hosts := make(map[int64][]float64, len(answer))
	for i := range answer {
		if answer[i].Ctx != 0 && len(answer[i].Frame) == 4 {
			hosts[answer[i].Ctx] = answer[i].Frame
		}
	}
	moves := make(map[key][2]float64)
	for _, w := range wanted {
		if host, ok := hosts[w.ctx]; ok {
			dx, dy := host[0]-w.frame[0], host[1]-w.frame[1] //nolint:gosec // both frames have four numbers (checked above)
			moves[w.key] = [2]float64{dx, dy}
			r.Placed = append(r.Placed, Placement{PID: w.key.pid, Window: w.key.window, Ctx: w.ctx, DX: roundPlaces(dx, 2), DY: roundPlaces(dy, 2)})
		}
	}
	r.Unmatched = len(wanted) - len(moves)
	for i := range nodes {
		n := &nodes[i]
		if n.Synthetic != "hosted" || n.WindowIndex == nil {
			continue
		}
		move, ok := moves[key{int(n.PID), *n.WindowIndex}]
		if !ok {
			continue
		}
		if len(n.Frame) == 4 {
			n.Frame = []float64{roundPlaces(n.Frame[0]+move[0], 2), roundPlaces(n.Frame[1]+move[1], 2), n.Frame[2], n.Frame[3]} //nolint:gosec // four numbers, checked above
		}
		if len(n.Center) == 2 {
			n.Center = []float64{roundPlaces(n.Center[0]+move[0], 2), roundPlaces(n.Center[1]+move[1], 2)} //nolint:gosec // two numbers, checked above
		}
	}
}

// occlude marks each visible hosted node the app covers: a view service draws through a remote view in the app's own
// hierarchy, and the app can put its own content above it. The app hit-tests each node's centre; where its topmost window
// answers app content the node is not visible (occluded by "app"). An app that shows no remote view leaves the nodes as
// they are (a sheet another process presents), except a keyboard's: see hideInputViews. The sheet of iOS's own (Parts.Sheet) is above the app.
func (r *Report) occlude(nodes []Node, parts *Parts) {
	if parts.Hit == nil {
		return
	}
	var centres []Point
	for i := range nodes {
		if n := &nodes[i]; n.Synthetic == "hosted" && n.Visible != nil && *n.Visible && len(n.Center) == 2 && !parts.Sheet.draws(n) {
			centres = append(centres, Point{roundPlaces(n.Center[0], 1), roundPlaces(n.Center[1], 1)})
			r.Checked++
		}
	}
	if len(centres) == 0 {
		return
	}
	slices.SortFunc(centres, func(a, b Point) int {
		if a.X != b.X {
			return cmpFloat(a.X, b.X)
		}
		return cmpFloat(a.Y, b.Y)
	})
	centres = slices.Compact(centres)
	if len(centres) > maxHitPoints {
		centres = centres[:maxHitPoints]
	}
	answer, err := parts.Hit(centres)
	switch {
	case err != nil:
		r.OcclusionFailed = true
		return
	case len(answer.Answers) != len(centres):
		r.OcclusionFailed = true
		return
	case answer.RemoteViews == 0:
		r.OcclusionNoRead = true
		r.NotShown = hideInputViews(nodes)
		return
	}
	r.RemoteViews = answer.RemoteViews
	covered := make(map[Point]bool, len(centres))
	for i, p := range centres {
		covered[p] = answer.Answers[i] == 0
	}
	for i := range nodes {
		n := &nodes[i]
		if n.Synthetic != "hosted" || n.Visible == nil || !*n.Visible || len(n.Center) != 2 || parts.Sheet.draws(n) {
			continue
		}
		if covered[Point{roundPlaces(n.Center[0], 1), roundPlaces(n.Center[1], 1)}] {
			hidden := false
			n.Visible, n.Occluded, n.OccludedBy = &hidden, true, "app"
			r.Occluded++
		}
	}
}

// draws says that n is a node of the sheet.
func (s *SystemSheet) draws(n *Node) bool { return s != nil && s.PID != 0 && int(n.PID) == s.PID }

// hideInputViews marks every node of a hosted window that holds a UIInputView not visible and returns how many: a custom
// keyboard is drawn only through the app's remote keyboard view, so when the app shows none its window is not on screen
// (#3029, MEASURED under load: the system keyboard showed while the extension's window was still screen-sized at (0,0),
// so never placed, and its keys were listed visible at the top of the screen, where a tap typed nothing).
func hideInputViews(nodes []Node) int {
	type key struct {
		pid    int32
		window int
	}
	keyboards := map[key]bool{}
	for i := range nodes {
		if n := &nodes[i]; n.Synthetic == "hosted" && n.Class == "UIInputView" && n.WindowIndex != nil {
			keyboards[key{n.PID, *n.WindowIndex}] = true
		}
	}
	hidden := 0
	for i := range nodes {
		n := &nodes[i]
		if n.Synthetic != "hosted" || n.WindowIndex == nil || n.Visible == nil || !*n.Visible || !keyboards[key{n.PID, *n.WindowIndex}] {
			continue
		}
		notShown := false
		n.Visible = &notShown
		hidden++
	}
	return hidden
}

// platter is where the alert's title sits when DisplayHost did not say.
var platter = []float64{51, 330, 300, 60}

// appendAlert adds the system alert's title, message and buttons as the topmost nodes: the title is the alert (its frame
// the platter, as XCUITest's Alert), the message its own text.
func appendAlert(nodes []Node, alert *AlertFile) []Node {
	if alert == nil {
		return nodes
	}
	type entry struct {
		name   string
		frame  []float64
		button bool
	}
	entries := []entry{{alert.Title, alert.Platter, false}, {alert.Message, alert.MessageFrame, false}}
	for i := range alert.Buttons {
		entries = append(entries, entry{alert.Buttons[i].Title, alert.Buttons[i].Frame, true})
	}
	visible := true
	for _, e := range entries {
		if e.name == "" {
			continue
		}
		frame := platter
		if len(e.frame) == 4 {
			frame = e.frame
		}
		nodes = append(nodes, Node{ID: NodeID(len(nodes)), //nolint:gosec // bounded by the tree limit
			Parent: -1, Class: "FrostlineSystemAlert", Synthetic: "system-alert", Label: e.name,
			Frame: slices.Clone(frame), Center: []float64{frame[0] + frame[2]/2, frame[1] + frame[3]/2}, Visible: &visible, Button: e.button})
	}
	return nodes
}

// roundPlaces rounds the exact decimal value of v to places digits, as Python's round(v, places) does.
func roundPlaces(v float64, places int) float64 {
	rounded, err := strconv.ParseFloat(strconv.FormatFloat(v, 'f', places, 64), 64)
	if err != nil {
		return v
	}
	return rounded
}

func cmpFloat(a, b float64) int {
	switch {
	case math.IsNaN(a) || a < b:
		return -1
	case a > b:
		return 1
	}
	return 0
}

// HitPointsArgument is the argument of the app's hit test: the points as "x,y" pairs joined by semicolons, each number as
// C's %g writes it (six significant digits).
func HitPointsArgument(points []Point) string {
	out := make([]byte, 0, 16*len(points))
	for i, p := range points {
		if i != 0 {
			out = append(out, ';')
		}
		out = append(out, formatG(p.X)...)
		out = append(out, ',')
		out = append(out, formatG(p.Y)...)
	}
	return string(out)
}

func formatG(v float64) string { return strconv.FormatFloat(v, 'g', 6, 64) }
