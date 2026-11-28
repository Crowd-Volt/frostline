// Package model holds the validated values shared by the core state machines.
//
// Every value has a Validate method that enforces the same invariants as the Python dataclass it ports. Adapters decode
// into these types and call Validate (or a New constructor) at the boundary. The machines validate their inputs again,
// so a hand-built invalid value is refused with *InvalidValue rather than producing a decision.
package model

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"math"
)

// InvalidValue reports a value that breaks a domain invariant. Field names the invariant, matching the Python text.
type InvalidValue struct {
	Field string
}

func (e *InvalidValue) Error() string { return "invalid value: " + e.Field }

func require(ok bool, field string) error {
	if ok {
		return nil
	}
	return &InvalidValue{Field: field}
}

// MonotonicNS is a host monotonic instant in nanoseconds.
type MonotonicNS int64

// HostDurationNS is a host duration in nanoseconds.
type HostDurationNS int64

// AppMilliseconds is a device (app clock) duration. It is unsigned 32-bit because the legacy input-plan duration field
// is, so an out-of-range hold cannot be represented.
type AppMilliseconds uint32

// MaxAppMS is the largest app duration.
const MaxAppMS = math.MaxUint32

// NewAppMilliseconds decodes an app duration, refusing negative values and values past MaxAppMS.
func NewAppMilliseconds(ms int64) (AppMilliseconds, error) {
	if ms < 0 || ms > MaxAppMS {
		return 0, &InvalidValue{Field: "app duration"}
	}
	return AppMilliseconds(ms), nil
}

// TimeScale is the time dilation factor of a session: one app millisecond takes TimeScale host milliseconds.
type TimeScale int64

// Valid reports whether the scale is in 1..1000.
func (s TimeScale) Valid() bool { return s >= 1 && s <= 1000 }

// DeviceID names a device slot.
type DeviceID string

// Generation numbers the claims of one device slot. Each claim allocates the next generation.
type Generation int64

// Revision numbers the writes of one device slot's snapshot.
type Revision int64

// AppEpoch numbers the app launches within one generation.
type AppEpoch int64

// Owner is the account that owns a session or an operation.
type Owner string

// RequestID is a caller-chosen mutation id, scoped to the owner and the session generation.
type RequestID string

// ScreenID identifies an accessibility screen.
type ScreenID string

// PlanID is the device injector's number for a delivered plan.
type PlanID int64

// Sequence numbers the captures of one observation stream.
type Sequence int64

// RenderRequestID names a render request the display served.
type RenderRequestID string

// SessionKey names one generation of a device session. A claim allocates a fresh generation.
type SessionKey struct {
	DeviceID   DeviceID
	Generation Generation
}

// Validate requires a device id and a non-negative generation.
func (k SessionKey) Validate() error {
	return require(k.DeviceID != "" && k.Generation >= 0, "session key")
}

// SessionPhase is the lifecycle phase recorded in a Snapshot.
type SessionPhase uint8

// The session phases.
const (
	PhaseClaimed SessionPhase = iota + 1
	PhaseBooting
	PhaseReady
	PhaseStopping
	PhaseFailed
	PhaseCleaning
	PhaseEnded
	PhaseCleaned
	// PhaseResetting is a generation the reset lane fenced: the previous generation's late effects are refused while
	// its processes are killed. It ends Ended, or boots again in the same (new) generation.
	PhaseResetting
)

func (p SessionPhase) String() string {
	switch p {
	case PhaseClaimed:
		return "claimed"
	case PhaseBooting:
		return "booting"
	case PhaseReady:
		return "ready"
	case PhaseStopping:
		return "stopping"
	case PhaseFailed:
		return "failed"
	case PhaseCleaning:
		return "cleaning"
	case PhaseEnded:
		return "ended"
	case PhaseCleaned:
		return "cleaned"
	case PhaseResetting:
		return "resetting"
	}
	return fmt.Sprintf("SessionPhase(%d)", uint8(p))
}

// Valid reports whether p is one of the declared phases.
func (p SessionPhase) Valid() bool { return p >= PhaseClaimed && p <= PhaseResetting }

// Terminal reports whether the generation has released its resources, so its slot can be claimed again.
func (p SessionPhase) Terminal() bool { return p == PhaseEnded || p == PhaseCleaned }

// SessionPhases lists every phase in declaration order.
func SessionPhases() []SessionPhase {
	return []SessionPhase{
		PhaseClaimed, PhaseBooting, PhaseReady, PhaseStopping, PhaseFailed, PhaseCleaning, PhaseEnded, PhaseCleaned,
		PhaseResetting,
	}
}

// Slot is the durable state of one device slot: Vacant or a claimed Snapshot. Use ValidateSlot at entry points: it
// refuses nil, pointers and foreign implementations before any method runs.
//
//sumtype:decl
type Slot interface{ isSlot() }

// ValidateSlot checks that s is a Vacant or Snapshot value and that its invariants hold.
func ValidateSlot(s Slot) error {
	switch s := s.(type) {
	case Snapshot:
		return s.Validate()
	case Vacant:
		return s.Validate()
	}
	return &InvalidValue{Field: "slot"}
}

// ReceiverEpoch identifies one incarnation of a device control server.
type ReceiverEpoch string

// ReceiverIdentity is the scope the control server uses for its request log.
type ReceiverIdentity struct {
	Epoch      ReceiverEpoch
	Generation Generation
}

// Validate checks the control protocol's epoch and generation.
func (r ReceiverIdentity) Validate() error {
	if len(r.Epoch) != 32 || r.Generation < 1 {
		return &InvalidValue{Field: "receiver identity"}
	}
	for _, digit := range r.Epoch {
		if (digit < '0' || digit > '9') && (digit < 'a' || digit > 'f') {
			return &InvalidValue{Field: "receiver epoch"}
		}
	}
	return nil
}

// Snapshot is the authoritative record of one claimed device session.
type Snapshot struct {
	Owner     Owner
	Session   SessionKey
	Revision  Revision
	AppEpoch  AppEpoch
	TimeScale TimeScale
	Phase     SessionPhase
}

func (Snapshot) isSlot() {}

// Validate checks the snapshot's invariants.
func (s Snapshot) Validate() error {
	if err := s.Session.Validate(); err != nil {
		return err
	}
	if err := require(s.Revision >= 0 && s.AppEpoch >= 0, "snapshot revision and epoch"); err != nil {
		return err
	}
	if err := require(s.TimeScale.Valid(), "time scale"); err != nil {
		return err
	}
	return require(s.Phase.Valid() && s.Owner != "", "session phase and owner")
}

// Vacant is an unclaimed device slot. Revision and Generation carry over from the last generation so that the next
// claim allocates a strictly newer generation and revision.
type Vacant struct {
	DeviceID   DeviceID
	Revision   Revision
	Generation Generation
}

func (Vacant) isSlot() {}

// Validate checks the vacant slot's invariants.
func (v Vacant) Validate() error {
	return require(v.DeviceID != "" && v.Revision >= 0 && v.Generation >= 0, "vacant slot")
}

// Space is the coordinate space of a point or rectangle.
type Space uint8

const (
	// SpaceInterface is the app's interface orientation.
	SpaceInterface Space = iota + 1
	// SpaceDisplay is the physical portrait display.
	SpaceDisplay
)

func (s Space) String() string {
	switch s {
	case SpaceInterface:
		return "interface"
	case SpaceDisplay:
		return "display"
	}
	return fmt.Sprintf("Space(%d)", uint8(s))
}

// Valid reports whether s is a declared space.
func (s Space) Valid() bool { return s == SpaceInterface || s == SpaceDisplay }

// Point is a finite coordinate in an explicit space.
type Point struct {
	X, Y  float64
	Space Space
}

// Validate requires finite coordinates and a declared space.
func (p Point) Validate() error {
	finite := !math.IsNaN(p.X) && !math.IsInf(p.X, 0) && !math.IsNaN(p.Y) && !math.IsInf(p.Y, 0)
	if err := require(finite, "finite coordinates"); err != nil {
		return err
	}
	return require(p.Space.Valid(), "coordinate space")
}

// Orientation is the interface orientation. Values match UIInterfaceOrientation.
type Orientation uint8

// The interface orientations.
const (
	Portrait       Orientation = 1
	UpsideDown     Orientation = 2
	LandscapeRight Orientation = 3
	LandscapeLeft  Orientation = 4
)

func (o Orientation) String() string {
	switch o {
	case Portrait:
		return "portrait"
	case UpsideDown:
		return "upside_down"
	case LandscapeRight:
		return "landscape_right"
	case LandscapeLeft:
		return "landscape_left"
	}
	return fmt.Sprintf("Orientation(%d)", uint8(o))
}

// Valid reports whether o is a declared orientation.
func (o Orientation) Valid() bool { return o >= Portrait && o <= LandscapeLeft }

// Orientations lists every orientation.
func Orientations() []Orientation {
	return []Orientation{Portrait, UpsideDown, LandscapeRight, LandscapeLeft}
}

// Geometry is the portrait display size and the current interface orientation.
type Geometry struct {
	Width, Height int64
	Orientation   Orientation
}

// Validate requires a positive size and a declared orientation.
func (g Geometry) Validate() error {
	if err := require(g.Width > 0 && g.Height > 0, "display geometry"); err != nil {
		return err
	}
	return require(g.Orientation.Valid(), "display orientation")
}

// Bounds is the width and height of space: the interface space of a landscape orientation swaps the display axes.
func (g Geometry) Bounds(space Space) (width, height int64) {
	if space == SpaceInterface && (g.Orientation == LandscapeRight || g.Orientation == LandscapeLeft) {
		return g.Height, g.Width
	}
	return g.Width, g.Height
}

// Expectation is one post-action requirement a tap can ask settle to verify.
type Expectation uint8

// The single expectations. Each is one bit of Expected.
const (
	ExpectVisible Expectation = 1 << iota
	ExpectGone
	ExpectChange
	ExpectNavigated
)

func (e Expectation) String() string {
	switch e {
	case ExpectVisible:
		return "visible"
	case ExpectGone:
		return "gone"
	case ExpectChange:
		return "change"
	case ExpectNavigated:
		return "navigated"
	}
	return fmt.Sprintf("Expectation(%d)", uint8(e))
}

// Expectations lists every single requirement in declaration order.
func Expectations() []Expectation {
	return []Expectation{ExpectVisible, ExpectGone, ExpectChange, ExpectNavigated}
}

// Expected is a set of requirements. The empty set is Python's Expectation.NONE, one member is a plain Expectation and
// two or more are a CompositeExpectation, so a composite containing NONE or a single-member composite cannot exist.
type Expected uint8

// ExpectNothing asks for no post-action requirement.
const ExpectNothing Expected = 0

const allExpectations = Expected(ExpectVisible | ExpectGone | ExpectChange | ExpectNavigated)

// Expect builds the set of requirements.
func Expect(requirements ...Expectation) Expected {
	var set Expected
	for _, r := range requirements {
		set |= Expected(r)
	}
	return set
}

// Has reports whether r is required.
func (e Expected) Has(r Expectation) bool { return e&Expected(r) != 0 }

// Requirements lists the members in declaration order.
func (e Expected) Requirements() []Expectation {
	var out []Expectation
	for _, r := range Expectations() {
		if e.Has(r) {
			out = append(out, r)
		}
	}
	return out
}

// Validate refuses bits that name no expectation.
func (e Expected) Validate() error { return require(e&^allExpectations == 0, "expectation") }

func (e Expected) String() string {
	if e == ExpectNothing {
		return "none"
	}
	s := ""
	for i, r := range e.Requirements() {
		if i > 0 {
			s += "+"
		}
		s += r.String()
	}
	return s
}

// WaitMode says whether a tap waits for settlement.
type WaitMode uint8

// The wait modes.
const (
	WaitSettle WaitMode = iota + 1
	WaitImmediate
)

func (w WaitMode) String() string {
	switch w {
	case WaitSettle:
		return "settle"
	case WaitImmediate:
		return "immediate"
	}
	return fmt.Sprintf("WaitMode(%d)", uint8(w))
}

// Valid reports whether w is a declared wait mode.
func (w WaitMode) Valid() bool { return w == WaitSettle || w == WaitImmediate }

// DeviceMode is how the device accepts input right now.
type DeviceMode uint8

// The device modes.
const (
	ModeControl DeviceMode = iota + 1
	ModeMailbox
	// ModeFrameStep is a frozen app clock: input queues until the next step.
	ModeFrameStep
)

func (m DeviceMode) String() string {
	switch m {
	case ModeControl:
		return "control"
	case ModeMailbox:
		return "mailbox"
	case ModeFrameStep:
		return "frame_step"
	}
	return fmt.Sprintf("DeviceMode(%d)", uint8(m))
}

// Valid reports whether m is a declared mode.
func (m DeviceMode) Valid() bool { return m >= ModeControl && m <= ModeFrameStep }

// DeviceModes lists every mode.
func DeviceModes() []DeviceMode { return []DeviceMode{ModeControl, ModeMailbox, ModeFrameStep} }

// Route is the injector route a plan uses.
type Route uint8

// The injector routes.
const (
	RouteControl Route = iota + 1
	RouteMailbox
)

func (r Route) String() string {
	switch r {
	case RouteControl:
		return "control"
	case RouteMailbox:
		return "mailbox"
	}
	return fmt.Sprintf("Route(%d)", uint8(r))
}

// Valid reports whether r is a declared route.
func (r Route) Valid() bool { return r == RouteControl || r == RouteMailbox }

// TapArgs are the decoded arguments of a coordinate tap.
type TapArgs struct {
	Point       Point
	Hold        AppMilliseconds
	Expectation Expected
	Wait        WaitMode
}

// Validate checks the point, the expectation set and the wait mode. Hold is bounded by its type.
func (a TapArgs) Validate() error {
	if err := a.Point.Validate(); err != nil {
		return err
	}
	if err := a.Expectation.Validate(); err != nil {
		return err
	}
	return require(a.Wait.Valid(), "tap wait mode")
}

// InputPlan is one admissible injection: display coordinates bound to a session generation and app epoch.
type InputPlan struct {
	// Gesture is set for a plan of many steps (a swipe, keys): the SHA-256 of its encoded steps, in hex. It is what tells
	// one request's plan from another's; Point and Hold are then zero.
	Gesture     string
	Session     SessionKey
	Point       Point
	AppEpoch    AppEpoch
	Hold        AppMilliseconds
	Route       Route
	Wait        WaitMode
	Expectation Expected
}

// Validate requires a display-space point bound to a valid generation and epoch.
func (p InputPlan) Validate() error { //nolint:gocritic // a value type: every caller holds a plan by value
	if err := p.Session.Validate(); err != nil {
		return err
	}
	if err := p.Point.Validate(); err != nil {
		return err
	}
	if err := require(p.AppEpoch >= 0 && p.Point.Space == SpaceDisplay, "input target"); err != nil {
		return err
	}
	if err := p.Expectation.Validate(); err != nil {
		return err
	}
	if p.Gesture != "" {
		if err := require(validDigest(p.Gesture) && p.Point == Point{Space: SpaceDisplay} && p.Hold == 0, "gesture plan"); err != nil {
			return err
		}
	}
	return require(p.Route.Valid() && p.Wait.Valid(), "plan route and wait")
}

func validDigest(text string) bool {
	if len(text) != 2*sha256.Size {
		return false
	}
	raw, err := hex.DecodeString(text)
	return err == nil && hex.EncodeToString(raw) == text
}

// Budget is a host deadline.
type Budget struct {
	Deadline MonotonicNS
}

// Validate requires a non-negative deadline.
func (b Budget) Validate() error { return require(b.Deadline >= 0, "host deadline") }
