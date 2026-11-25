// Package validated carries immutable, format-checked guest evidence.
package validated

import (
	"fmt"
	"image"
	"io"
	"slices"
	"syscall"
	"time"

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
	alert   *observe.SystemAlert
	nodes   []observe.Node
	skipped []observe.SkippedNode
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
func MintTree(nodes []observe.Node, alert *observe.SystemAlert, skipped []observe.SkippedNode) Validated[Tree] {
	return Validated[Tree]{value: Tree{nodes: nodes, alert: alert, skipped: skipped}, valid: true}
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
