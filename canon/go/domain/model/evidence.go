package model

import (
	"fmt"
	"slices"
)

// Receipt is the identity of an injector receipt: the generation and epoch it was delivered to, the request it answers
// and when the host received it.
type Receipt struct {
	RequestID RequestID
	Session   SessionKey
	AppEpoch  AppEpoch
	At        MonotonicNS
	// InjectorPlan is the device injector's plan number, or 0 when the route does not report one.
	InjectorPlan PlanID
	// StretchedMS is by how many milliseconds the gesture took longer than planned because the app read it late; 0 when it did not. Only the
	// call that sent it hears it: the journal does not keep it.
	StretchedMS int64
}

// Validate checks the receipt identity.
func (r Receipt) Validate() error {
	if err := r.Session.Validate(); err != nil {
		return err
	}
	if err := require(r.InjectorPlan >= 0, "injector plan number"); err != nil {
		return err
	}
	if err := require(r.StretchedMS >= 0, "gesture stretch"); err != nil {
		return err
	}
	return require(r.AppEpoch >= 0 && r.At >= 0 && r.RequestID != "", "receipt identity")
}

// ActionReceipt says what the injector confirmed: a queued gesture or a delivered one. Read it with ReceiptOf and check
// it with ValidateReceipt: both refuse nil, pointers and foreign implementations, so a method never runs on them.
//
//sumtype:decl
type ActionReceipt interface{ isActionReceipt() }

// ReceiptOf returns the identity of a QueuedReceipt or DeliveredReceipt value, or ok == false for anything else.
func ReceiptOf(r ActionReceipt) (Receipt, bool) {
	switch r := r.(type) {
	case QueuedReceipt:
		return r.Receipt, true
	case DeliveredReceipt:
		return r.Receipt, true
	}
	return Receipt{}, false
}

// ValidateReceipt checks that r is a receipt value with a valid identity.
func ValidateReceipt(r ActionReceipt) error {
	receipt, ok := ReceiptOf(r)
	if !ok {
		return &InvalidValue{Field: "receipt"}
	}
	return receipt.Validate()
}

// QueuedReceipt means the device accepted a queued gesture (for example while the app clock is frozen). It does not
// prove delivery, and nothing may reinject on its account.
type QueuedReceipt struct{ Receipt }

// DeliveredReceipt means the injector confirmed delivery.
type DeliveredReceipt struct{ Receipt }

func (QueuedReceipt) isActionReceipt()    {}
func (DeliveredReceipt) isActionReceipt() {}

// Rect is an evidence rectangle. Width and height are positive.
type Rect struct {
	X, Y, Width, Height int64
	Space               Space
}

// Validate requires a positive size and a declared space.
func (r Rect) Validate() error {
	if err := require(r.Width > 0 && r.Height > 0, "evidence rectangle"); err != nil {
		return err
	}
	return require(r.Space.Valid(), "evidence rectangle space")
}

// Evidence is one channel of a presented observation. Check it with ValidateEvidence.
//
//sumtype:decl
type Evidence interface{ isEvidence() }

// ValidateEvidence checks that e is one of the evidence values and that its invariants hold.
func ValidateEvidence(e Evidence) error {
	switch e := e.(type) {
	case Activity:
		return e.Validate()
	case LayerHash:
		return e.Validate()
	case LayerHashUnavailable:
		return nil
	case AX:
		return e.Validate()
	case PixelDiff:
		return e.Validate()
	}
	return &InvalidValue{Field: "evidence"}
}

// Activity is the display activity counter: Count increases with each render, Damage is the area the last render
// changed, AnimationPending means the app has animations in flight, DemandServed names the render request it served.
type Activity struct {
	Damage *Rect
	// DemandServed is the render request this activity served, or "" for none.
	DemandServed     RenderRequestID
	Count            int64
	AnimationPending bool
}

func (Activity) isEvidence() {}

// Validate requires a non-negative count and a valid damage rectangle.
func (a Activity) Validate() error {
	if err := require(a.Count >= 0, "activity count"); err != nil {
		return err
	}
	if a.Damage != nil {
		return a.Damage.Validate()
	}
	return nil
}

// LayerHash is a fingerprint of the presented layer tree. Pinned means the hash covers a pinned layer set, so two
// pinned hashes can be compared.
type LayerHash struct {
	Value  string
	Pinned bool
}

func (LayerHash) isEvidence() {}

// Validate requires a fingerprint.
func (h LayerHash) Validate() error { return require(h.Value != "", "layer fingerprint") }

// LayerHashUnavailable means layer pinning or hashing failed closed.
type LayerHashUnavailable struct{}

func (LayerHashUnavailable) isEvidence() {}

// AX is accessibility evidence about the tap's expectation target.
type AX struct {
	Frame *Rect
	// GoneTargetPresent is set when a composite visible+gone request inspected a second target for "gone".
	GoneTargetPresent *bool
	// ScreenID identifies the screen, or "" when unknown.
	ScreenID      ScreenID
	StableReads   int64
	TargetPresent bool
	Hit           bool
}

func (AX) isEvidence() {}

// Validate requires a target behind any hit or frame.
func (a AX) Validate() error {
	if err := require(a.StableReads >= 0, "AX read count"); err != nil {
		return err
	}
	if err := require(!a.Hit || a.TargetPresent, "AX hit requires a target"); err != nil {
		return err
	}
	if err := require(a.Frame == nil || a.TargetPresent, "AX frame requires a target"); err != nil {
		return err
	}
	if a.Frame != nil {
		return a.Frame.Validate()
	}
	return nil
}

// TileDamage is the set of changed tiles out of Total. Tiles is sorted and unique; build it with NewTileDamage.
type TileDamage struct {
	Tiles []int64
	Total int64
}

// NewTileDamage sorts and deduplicates tiles and validates the result.
func NewTileDamage(tiles []int64, total int64) (TileDamage, error) {
	sorted := slices.Clone(tiles)
	slices.Sort(sorted)
	d := TileDamage{Tiles: slices.Compact(sorted), Total: total}
	return d, d.Validate()
}

// Validate requires a non-empty, sorted, unique tile set within Total.
func (d TileDamage) Validate() error {
	if err := require(len(d.Tiles) > 0 && d.Total > 0, "tile damage"); err != nil {
		return err
	}
	if err := require(d.Tiles[0] >= 0 && d.Tiles[len(d.Tiles)-1] < d.Total, "tile damage bounds"); err != nil {
		return err
	}
	for i := 1; i < len(d.Tiles); i++ {
		if d.Tiles[i] <= d.Tiles[i-1] {
			return &InvalidValue{Field: "tile damage order"}
		}
	}
	return nil
}

// Union merges two tile sets over the same total.
func (d TileDamage) Union(other TileDamage) TileDamage {
	merged := append(slices.Clone(d.Tiles), other.Tiles...)
	slices.Sort(merged)
	return TileDamage{Tiles: slices.Compact(merged), Total: d.Total}
}

// PixelDiff compares the presented pixels with the previous capture. Changed is nil when nothing changed.
type PixelDiff struct {
	Changed    *Rect
	TileDamage *TileDamage
}

func (PixelDiff) isEvidence() {}

// Validate requires bounds behind any tile damage.
func (p PixelDiff) Validate() error {
	if err := require(p.TileDamage == nil || p.Changed != nil, "tile damage needs bounds"); err != nil {
		return err
	}
	if p.Changed != nil {
		if err := p.Changed.Validate(); err != nil {
			return err
		}
	}
	if p.TileDamage != nil {
		return p.TileDamage.Validate()
	}
	return nil
}

// EvidenceKind names the channel of an Evidence value.
type EvidenceKind uint8

// The evidence kinds.
const (
	KindActivity EvidenceKind = iota + 1
	KindLayerHash
	KindLayerHashUnavailable
	KindAX
	KindPixelDiff
)

func (k EvidenceKind) String() string {
	switch k {
	case KindActivity:
		return "activity"
	case KindLayerHash:
		return "layer_hash"
	case KindLayerHashUnavailable:
		return "layer_hash_unavailable"
	case KindAX:
		return "ax"
	case KindPixelDiff:
		return "pixel_diff"
	}
	return fmt.Sprintf("EvidenceKind(%d)", uint8(k))
}

// KindOf returns the channel of e, or 0 for nil.
func KindOf(e Evidence) EvidenceKind {
	switch e.(type) {
	case Activity:
		return KindActivity
	case LayerHash:
		return KindLayerHash
	case LayerHashUnavailable:
		return KindLayerHashUnavailable
	case AX:
		return KindAX
	case PixelDiff:
		return KindPixelDiff
	}
	return 0
}

// SampleIdentity binds an observation to a generation, app epoch, capture sequence and capture time.
type SampleIdentity struct {
	Session  SessionKey
	AppEpoch AppEpoch
	Sequence Sequence
	At       MonotonicNS
}

// Validate requires a valid session and non-negative epoch, sequence and time.
func (s SampleIdentity) Validate() error {
	if err := s.Session.Validate(); err != nil {
		return err
	}
	return require(s.AppEpoch >= 0 && s.Sequence >= 0 && s.At >= 0, "sample identity")
}

// Observation is what the device returned for one evidence request. Missing, stale, accessibility-only and presented
// samples stay distinguishable, and only Presented can corroborate settlement. IdentityOf and ValidateObservation
// cover every member.
//
//sumtype:decl
type Observation interface{ isObservation() }

// Presented is a current observation of the presentation. PresentedAt is the last draw time and Sample.At the capture
// time. Fresh AX plus activity can confirm a static presentation without a new draw.
type Presented struct {
	Evidence    []Evidence
	Sample      SampleIdentity
	PresentedAt MonotonicNS
}

// AXOnly is accessibility-model evidence with no presentation behind it (Python's ModelOnly).
type AXOnly struct {
	Evidence AX
	Sample   SampleIdentity
}

// Stale is an observation the device knows is out of date.
type Stale struct{ Sample SampleIdentity }

// Missing is a torn or unavailable capture.
type Missing struct{ Sample SampleIdentity }

func (Presented) isObservation() {}
func (AXOnly) isObservation()    {}
func (Stale) isObservation()     {}
func (Missing) isObservation()   {}

// IdentityOf is the sample an observation describes. A nil observation has the zero identity.
func IdentityOf(o Observation) SampleIdentity {
	switch o := o.(type) {
	case Presented:
		return o.Sample
	case AXOnly:
		return o.Sample
	case Stale:
		return o.Sample
	case Missing:
		return o.Sample
	}
	return SampleIdentity{}
}

// ValidateObservation checks an observation's invariants. A presentation needs evidence, at most one item per channel
// when there are several, no contradictory layer evidence, and a presentation time no later than the capture.
func ValidateObservation(o Observation) error {
	switch o := o.(type) {
	case Presented:
		return validatePresented(&o)
	case AXOnly:
		if err := o.Sample.Validate(); err != nil {
			return err
		}
		return o.Evidence.Validate()
	case Stale:
		return o.Sample.Validate()
	case Missing:
		return o.Sample.Validate()
	}
	return &InvalidValue{Field: "observation"}
}

func validatePresented(p *Presented) error {
	if err := p.Sample.Validate(); err != nil {
		return err
	}
	if err := require(0 <= p.PresentedAt && p.PresentedAt <= p.Sample.At, "presentation timestamp"); err != nil {
		return err
	}
	if err := require(len(p.Evidence) > 0, "presentation evidence"); err != nil {
		return err
	}
	var seen [KindPixelDiff + 1]bool
	for _, item := range p.Evidence {
		if err := ValidateEvidence(item); err != nil {
			return err
		}
		kind := KindOf(item)
		if len(p.Evidence) > 1 && seen[kind] {
			return &InvalidValue{Field: "duplicate evidence"}
		}
		seen[kind] = true
	}
	return require(!seen[KindLayerHash] || !seen[KindLayerHashUnavailable], "contradictory layer evidence")
}
