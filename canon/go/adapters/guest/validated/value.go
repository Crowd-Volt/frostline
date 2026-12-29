// Package validated carries immutable, format-checked guest evidence.
package validated

import (
	"cmp"
	"fmt"
	"image"
	"io"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// Payload is a supported format whose validator lives in this package.
type Payload interface {
	Tree | PNG | RGBA | Presentation
}

// Validated carries a value issued only after guest format validation.
// Its zero value carries no evidence.
type Validated[T Payload] struct {
	value T
	valid bool
}

// Value returns the checked payload and whether it was issued by a validator.
func (v *Validated[T]) Value() (T, bool) { return v.value, v.valid }

// Tree contains a validated accessibility reply.
type Tree struct {
	alert *observe.SystemAlert
	cut   *observe.TreeCut
	// ext holds what only the full-tree read uses, off the value a method copies.
	ext     *treeExt
	nodes   []observe.Node
	skipped []observe.SkippedNode
}

type treeExt struct {
	sheet   *observe.SystemSheet
	reply   []byte
	windows []observe.Window
}

// Reply is the resident's reply as it came (the fields of it that are not nodes: counts, timings, limits, scrollers).
func (t Tree) Reply() []byte {
	if t.ext == nil {
		return nil
	}
	return t.ext.reply
}

// Cut says what this tree read left out, or is nil for a whole screen.
func (t Tree) Cut() *observe.TreeCut {
	if t.cut == nil {
		return nil
	}
	cut := *t.cut
	if cut.Frontmost != nil {
		kept := *cut.Frontmost
		cut.Frontmost = &kept
	}
	return &cut
}

// Windows lists the windows the resident tree reported (frames in display points).
func (t Tree) Windows() []observe.Window {
	if t.ext == nil {
		return nil
	}
	return slices.Clone(t.ext.windows)
}

// Complete adds the view-service trees and the system alert to the app's tree (observe.Compose), and says what it did. The
// parts come from guest validation too, so the result is as checked as the tree it extends.
func (t Tree) Complete(parts *observe.Parts) (Tree, observe.Report) {
	parts.Windows = t.Windows()
	nodes, report := observe.Compose(t.nodes, parts)
	out := t
	out.nodes = nodes
	for i := range parts.Hosted {
		out.cut = out.cut.Join(parts.Hosted[i].Cut)
	}
	if parts.Alert != nil {
		out.alert = &observe.SystemAlert{Title: parts.Alert.Title, Message: parts.Alert.Message, Serial: parts.Alert.Serial}
		for i := range parts.Alert.Buttons {
			out.alert.Buttons = append(out.alert.Buttons, parts.Alert.Buttons[i].Title)
		}
	}
	if parts.Sheet != nil {
		var ext treeExt
		if t.ext != nil {
			ext = *t.ext
		}
		ext.sheet = parts.Sheet
		out.ext = &ext
	}
	return out, report
}

// Nodes lists the checked nodes in tree order (a copy of the list; each node's own slices are the tree's).
func (t Tree) Nodes() []observe.Node { return slices.Clone(t.nodes) }

// SystemAlert is the system alert the tree carries (the resident's own, or the one DisplayHost's file added), or nil.
func (t Tree) SystemAlert() *observe.SystemAlert {
	if t.alert == nil {
		return nil
	}
	alert := *t.alert
	alert.Buttons = slices.Clone(alert.Buttons)
	return &alert
}

// SystemSheet is the sheet of iOS's own that is above the app, or nil.
func (t Tree) SystemSheet() *observe.SystemSheet {
	if t.ext == nil || t.ext.sheet == nil {
		return nil
	}
	sheet := *t.ext.sheet
	return &sheet
}

// Skipped lists the nodes validation dropped or normalized, in payload order.
func (t Tree) Skipped() []observe.SkippedNode { return slices.Clone(t.skipped) }

// Labels summarizes the validated nodes without exposing the backing tree.
func (t Tree) Labels(opts observe.LabelOptions) observe.LabelSummary {
	out := observe.SummarizeLabels(t.nodes, opts)
	out.Terminal()
	for i := range t.skipped {
		if t.skipped[i].Dropped {
			out.Skipped++
		}
	}
	if t.alert != nil {
		alert := *t.alert
		alert.Buttons = slices.Clone(alert.Buttons)
		out.SystemAlert = &alert
	}
	out.SystemSheet = t.SystemSheet()
	return out
}

// MatchLabels selects visible nodes from the checked accessibility tree.
func (t Tree) MatchLabels(label string, contains bool, opts observe.LabelOptions) []observe.LabelMatch {
	matches := observe.MatchLabels(t.nodes, label, contains, opts)
	for i := range matches {
		matches[i].Terminal()
	}
	return matches
}

// RefRows projects the checked tree using the legacy reference ordering. Rows
// carry the guest's strings unchanged, as the reference file requires. Pass a
// row through RefRow.Terminal before it reaches a terminal or a caller.
func (t Tree) RefRows(opts observe.LabelOptions, scope string, generation uint64) ([]observe.RefRow, error) {
	rows, err := observe.BuildRefRows(t.nodes, opts, scope, generation)
	if err != nil {
		return nil, fmt.Errorf("project accessibility refs: %w", err)
	}
	return rows, nil
}

// LocatorNodes returns detached accessibility targets in observation order. Strings are the guest's raw text: the locator
// compares them as Python does, and nothing here prints them. Transient follows Python's _transient_target: an edit-menu label,
// or a node under a keyboard key, keyboard, edit menu, callout or context menu.
func (t Tree) LocatorNodes() []locator.Node {
	byID := make(map[observe.NodeID]int, len(t.nodes))
	for i := range t.nodes {
		byID[t.nodes[i].ID] = i
	}
	nodes := make([]locator.Node, 0, len(t.nodes))
	for i := range t.nodes {
		n := &t.nodes[i]
		if n.Visible != nil && !*n.Visible || len(n.Center) != 2 {
			continue
		}
		node := locator.Node{Center: &model.Point{X: n.Center[0], Y: n.Center[1], Space: model.SpaceInterface},
			ID: locator.Identifier(n.Identifier), Label: n.Label, Text: n.Text, Class: n.Class,
			Frame: slices.Clone(n.Frame), Visible: true, Secure: n.Secure || n.IsSecure, Button: n.Button, Transient: t.transient(i, byID), StatusBar: statusBarNode(n)}
		if node.Secure {
			node.Label, node.Text = "", ""
		}
		nodes = append(nodes, node)
	}
	return withStatusBarContext(nodes)
}

// Named lists the visible nodes that have a name, as the last-action record fingerprints them (Python's evidence_node_key): a
// node counts when the guest says it is visible, and its name is its label, else its text, else its identifier. The strings are
// the guest's, unchanged, and a system alert's title, message and buttons follow as the nodes Python adds for it.
func (t Tree) Named() []locator.Named {
	named := make([]locator.Named, 0, len(t.nodes))
	for i := range t.nodes {
		n := &t.nodes[i]
		if n.Visible == nil || !*n.Visible {
			continue
		}
		name := cmp.Or(n.Label, n.Text, n.Identifier)
		if name != "" {
			named = append(named, locator.Named{Name: name, Class: n.Class, ID: n.Identifier})
		}
	}
	if t.alert != nil {
		for _, name := range append([]string{t.alert.Title, t.alert.Message}, t.alert.Buttons...) {
			if name != "" {
				named = append(named, locator.Named{Name: name, Class: "FrostlineSystemAlert"})
			}
		}
	}
	return named
}

// withStatusBarContext keeps the status-bar mark of a node found by name only when the screen shows the status bar some other
// way: a status-bar class node, or a Wi-Fi, battery or carrier item in the band. A clock-looking label alone is the app's (a
// full-screen HUD timer "0:42" with no status bar over it changes when it ticks). This is Python's status_bar_ids.
func withStatusBarContext(nodes []locator.Node) []locator.Node {
	anchored := false
	for i := range nodes {
		if nodes[i].StatusBar && (statusBarClass.MatchString(nodes[i].Class) || !statusClock.MatchString(nodeName(&nodes[i]))) {
			anchored = true
			break
		}
	}
	if !anchored {
		for i := range nodes {
			nodes[i].StatusBar = false
		}
	}
	return nodes
}

func nodeName(n *locator.Node) string {
	if n.Label != "" {
		return n.Label
	}
	return n.Text
}

// transient reports whether node i is UI that may be gone after a wait, so a tap must not wait for a quiet screen first.
func (t Tree) transient(i int, byID map[observe.NodeID]int) bool {
	if isEditMenuLabel(t.nodes[i].Label) {
		return true
	}
	cur := i
	for hops := 0; hops < 40; hops++ {
		class := t.nodes[cur].Class
		for _, marker := range []string{"UIKBKey", "UIKeyboard", "EditMenu", "UICallout", "_UIContextMenu", "Snackbar", "Toast"} {
			if strings.Contains(class, marker) {
				return true
			}
		}
		next, ok := byID[t.nodes[cur].Parent]
		if !ok || next == cur {
			return false
		}
		cur = next
	}
	return false
}

var (
	statusBarClass = regexp.MustCompile(`^(_?UIStatusBar|STUIStatusBar)`)
	statusBarName  = regexp.MustCompile(`(?i)wi-?fi|battery|cellular|signal|carrier|\bbars?\b|airplane|\bvpn\b|\blte\b|\b[345]g\b`)
	statusClock    = regexp.MustCompile(`(?i)^\d{1,2}:\d{2}(?:[\s\p{Z}]?[AP]M)?$`)
)

// titleZoneTop is where the navigation bar's title zone starts (Python's NAV_TITLE_ZONE): by name, only an item above it is the
// status bar's, so a title named "Wi-Fi" is the app's.
const titleZoneTop = 40

// statusBarNode mirrors Python's status_bar_node: a UIKit status-bar class, or a clock, Wi-Fi, battery or carrier label whose centre
// is above the title zone.
func statusBarNode(n *observe.Node) bool {
	if statusBarClass.MatchString(n.Class) {
		return true
	}
	name := n.Label
	if name == "" {
		name = n.Text
	}
	return len(n.Center) == 2 && n.Center[1] < titleZoneTop && name != "" && (statusClock.MatchString(name) || statusBarName.MatchString(name))
}

func isEditMenuLabel(label string) bool {
	switch label {
	case "Select All", "Select", "Copy", "Cut", "Paste", "Delete", "Look Up", "Translate", "Share…", "Share...", "AutoFill",
		"Replace…", "Format", "Undo", "Redo", "Scan Text", "Insert from iPhone":
		return true
	}
	return false
}

// PNG contains a validated compressed frame.
type PNG struct {
	reader func() io.Reader
	source Source
	size   image.Point
}

// Source returns file provenance preserved by validation.
func (p *PNG) Source() Source { return p.source }

// Size returns the validated pixel dimensions.
func (p *PNG) Size() image.Point { return p.size }

// Reader returns an independent cursor over the original PNG.
func (p *PNG) Reader() io.Reader { return p.reader() }

// MintTree is reserved for the guest validation boundary.
func MintTree(nodes []observe.Node, alert *observe.SystemAlert, skipped []observe.SkippedNode, cut *observe.TreeCut,
	windows []observe.Window, reply []byte) Validated[Tree] {
	return Validated[Tree]{value: Tree{nodes: nodes, alert: alert, skipped: skipped, cut: cut, ext: &treeExt{windows: windows, reply: reply}}, valid: true}
}

// MintPNG is reserved for the guest validation boundary. reader must return
// a fresh cursor over the same immutable snapshot on every call.
func MintPNG(size image.Point, source *Source, reader func() io.Reader) Validated[PNG] {
	return Validated[PNG]{value: PNG{size: size, source: *source, reader: reader}, valid: true}
}

// Inode identifies a pinned filesystem object.
type Inode struct {
	Device uint64
	Number uint64
}

// Source records where a snapshot came from. Filesystem times are guest
// metadata. A caller must use host state to establish freshness.
type Source struct {
	Captured  time.Time
	Name      string
	Directory Inode
	File      Inode
	Size      int64
	Modified  syscall.Timespec
	Changed   syscall.Timespec
	UID       uint32
	Mode      uint32 // permission bits when read (REVIEW-1614: a reader may refuse a file others could write)
}

// RGBA contains packed, validated RGBA8 pixels.
type RGBA struct {
	reader func() io.Reader
	size   image.Point
}

// Size returns the checked display dimensions.
func (p *RGBA) Size() image.Point { return p.size }

// Reader returns an independent cursor over the checked pixels.
func (p *RGBA) Reader() io.Reader { return p.reader() }

// MintRGBA is reserved for the guest validation boundary.
func MintRGBA(size image.Point, reader func() io.Reader) Validated[RGBA] {
	return Validated[RGBA]{value: RGBA{size: size, reader: reader}, valid: true}
}

// PresentCount is the resident display activity counter.
type PresentCount uint64

// Presentation is a validated counter change.
type Presentation struct {
	count PresentCount
}

// Count returns the observed activity counter.
func (p Presentation) Count() PresentCount { return p.count }

// MintPresentation is reserved for the guest validation boundary.
func MintPresentation(count PresentCount) Validated[Presentation] {
	return Validated[Presentation]{value: Presentation{count: count}, valid: true}
}
