package fls1

// Message is one FLS1 message, either direction.
//
//sumtype:decl
type Message interface{ tag() Tag }

// TagOf is a message's tag.
func TagOf(m Message) Tag { return m.tag() }

// Hello opens a stream (host → viewer). Inputs is v1.1: the input kinds the host relays.
type Hello struct {
	Device   string
	Media    float64
	MonoNS   uint64
	Features uint64
	Inputs   uint64
	Width    float32
	Height   float32
	Scale    float32
	Major    uint16
	Minor    uint16
}

// Snapshot is the whole scene: the viewer discards its state and applies Ops.
type Snapshot struct {
	Ops        []Op
	Media      float64
	DisplayCtx uint64
	Seq        uint32
}

// Commit is one device frame's changes, applied atomically at Media.
type Commit struct {
	Ops   []Op
	Media float64
	Seq   uint32
}

// Clock carries the device's media clock. TimeScale is how fast it runs against the host's: 1, 1/N under --time-scale N, 0 while held
// by a frame step (the screen's scale is Hello's).
type Clock struct {
	Media       float64
	MonoNS      uint64
	TimeScale   float32
	Orientation uint8 // appended in 1.1: the device's interface orientation (Portrait, LandscapeLeft, ...)
}

// Tile is host-rendered pixels for a tile node. W and H are present for CodecRaw only.
type Tile struct {
	Bytes  []byte
	TileID uint64
	Media  float64
	W      uint64
	H      uint64
	Codec  uint8
}

// Image is a small image inline, PNG bytes.
type Image struct {
	Bytes  []byte
	W      uint64
	H      uint64
	Hash   Hash
	Format uint8
}

// Bye ends a stream.
type Bye struct{ Reason string }

// Pong answers a Ping (v1.1): the viewer's time echoed, and the host media time when the ping was read.
type Pong struct {
	ID         uint32
	ViewerTime float64
	Media      float64
}

// InputAck says when an input reached the device (v1.1): host media time at injection, and a status.
type InputAck struct {
	InputSeq uint64
	Media    float64
	Status   uint8
}

// Input statuses.
const (
	AckDone        uint8 = 0
	AckRefused     uint8 = 1
	AckUnsupported uint8 = 2
	AckDropped     uint8 = 3 // coalesced or over the rate cap
)

// RawImage is the tap's image delivery to the relay (never sent to a viewer): canonical pixels, which the relay hashes
// itself before it serves them.
type RawImage struct {
	Pixels []byte
	W      uint64
	H      uint64
	Hash   Hash
	Format uint8
}

// Features is what the viewer draws natively (viewer → host).
type Features struct{ Bits uint64 }

// Resync asks for a SNAPSHOT.
type Resync struct {
	Why     string
	LastSeq uint32
}

// Touch phases.
const (
	PhaseBegan     uint8 = 0
	PhaseMoved     uint8 = 1
	PhaseEnded     uint8 = 2
	PhaseCancelled uint8 = 3
)

// Touch is one touch sample, in display points. InputSeq (v1.1) numbers every input message of one viewer.
type Touch struct {
	Phase      uint8
	Finger     uint8
	X, Y       float32
	ViewerTime float64
	InputSeq   uint64
}

// Touch phases.
const (
	TouchBegan     uint8 = 0
	TouchMoved     uint8 = 1
	TouchEnded     uint8 = 2
	TouchCancelled uint8 = 3
)

// Key is a hardware key, by `frostline key` name.
type Key struct {
	Name     string
	InputSeq uint64
	Down     bool
}

// Text types a string (v1.1).
type Text struct {
	Text     string
	InputSeq uint64
}

// Button presses a device button (v1.1).
type Button struct {
	Button   uint8
	Action   uint8
	InputSeq uint64
}

// Buttons and actions.
const (
	ButtonHome       uint8 = 0
	ButtonLock       uint8 = 1
	ButtonVolumeUp   uint8 = 2
	ButtonVolumeDown uint8 = 3
	ButtonCount      uint8 = 4

	ActionPress     uint8 = 0
	ActionLongPress uint8 = 1
	ActionDouble    uint8 = 2
	ActionCount     uint8 = 3
)

// Rotate turns the device (v1.1).
type Rotate struct {
	Orientation uint8
	InputSeq    uint64
}

// Orientations.
const (
	Portrait           uint8 = 0
	LandscapeLeft      uint8 = 1
	LandscapeRight     uint8 = 2
	PortraitUpsideDown uint8 = 3
)

// Ping asks for a Pong (v1.1).
type Ping struct {
	ID         uint32
	ViewerTime float64
}

// Tag implementations.
func (Hello) tag() Tag    { return TagHello }
func (Snapshot) tag() Tag { return TagSnapshot }
func (Commit) tag() Tag   { return TagCommit }
func (Clock) tag() Tag    { return TagClock }
func (Tile) tag() Tag     { return TagTile }
func (Image) tag() Tag    { return TagImage }
func (Bye) tag() Tag      { return TagBye }
func (Pong) tag() Tag     { return TagPong }
func (InputAck) tag() Tag { return TagInputAck }
func (RawImage) tag() Tag { return TagRawImage }
func (Features) tag() Tag { return TagFeatures }
func (Resync) tag() Tag   { return TagResync }
func (Touch) tag() Tag    { return TagTouch }
func (Key) tag() Tag      { return TagKey }
func (Text) tag() Tag     { return TagText }
func (Button) tag() Tag   { return TagButton }
func (Rotate) tag() Tag   { return TagRotate }
func (Ping) tag() Tag     { return TagPing }

// Op is one scene op inside SNAPSHOT/COMMIT.
//
//sumtype:decl
type Op interface{ opcode() uint8 }

// Opcodes.
const (
	OpCtx     uint8 = 0x01
	OpCtxDrop uint8 = 0x02
	OpNode    uint8 = 0x03
	OpDrop    uint8 = 0x04
	OpKids    uint8 = 0x05
	OpProps   uint8 = 0x06
	OpPath    uint8 = 0x07
	OpAnim    uint8 = 0x08
	OpUnanim  uint8 = 0x09
)

// CtxOp declares a context or replaces its root.
type CtxOp struct{ Ctx, Root uint64 }

// CtxDropOp forgets a context.
type CtxDropOp struct{ Ctx uint64 }

// NodeOp creates a node with default properties.
type NodeOp struct {
	ID   uint64
	Kind uint8
	Ctx  uint64
}

// DropOp deletes a node.
type DropOp struct{ ID uint64 }

// KidsOp sets the full ordered child list.
type KidsOp struct {
	Kids []uint64
	ID   uint64
}

// PathOp defines a path by hash.
type PathOp struct {
	Verbs  []byte
	Floats []float32
	Hash   Hash
}

// AnimOp attaches or replaces an animation.
type AnimOp struct {
	Key  string
	Anim Animation
	ID   uint64
}

// UnanimOp removes an animation.
type UnanimOp struct {
	Key string
	ID  uint64
}

// Opcode implementations.
func (CtxOp) opcode() uint8     { return OpCtx }
func (CtxDropOp) opcode() uint8 { return OpCtxDrop }
func (NodeOp) opcode() uint8    { return OpNode }
func (DropOp) opcode() uint8    { return OpDrop }
func (KidsOp) opcode() uint8    { return OpKids }
func (PropsOp) opcode() uint8   { return OpProps }
func (PathOp) opcode() uint8    { return OpPath }
func (AnimOp) opcode() uint8    { return OpAnim }
func (UnanimOp) opcode() uint8  { return OpUnanim }

// Node kinds (5.1).
const (
	KindLayer      uint8 = 0
	KindHostLink   uint8 = 1
	KindShape      uint8 = 2
	KindGradient   uint8 = 3
	KindTransform  uint8 = 4
	KindReplicator uint8 = 5
	KindBackdrop   uint8 = 6
	KindPortal     uint8 = 7
	KindSDF        uint8 = 8
	KindSDFElement uint8 = 9
	KindSurface    uint8 = 10
	KindTile       uint8 = 11
	KindEmitter    uint8 = 12
	KindText       uint8 = 13
	KindCount      uint8 = 14
)

// Property group bits (5.2).
const (
	GBounds = iota
	GPosition
	GAnchor
	GZ
	GTransform
	GSublayerTransform
	GOpacity
	GFlags
	GCorners
	GBackground
	GBorder
	GShadow
	GMask
	GContents
	GTint
	GFilters
	GBackgroundFilters
	GCompositingFilter
	GShape
	GGradient
	GTiming
	GName
	GHostCtx
	GTile
	GUnsupported
	GReplicator
	GBackdrop
	GPortal
	GSDF
	// Form 2's groups: only a reader that says it knows form 2 gets them (Viewer.Form), beside a word of GUnsupported that
	// begins with a plus and says what an older reader leaves out.
	GWaits    // the picture the node waits for, or one that stands in for it: as GContents
	GMesh     // a mesh that moves the lines of a grid
	GFilters2 // the node's filters in full, when GFilters cannot carry one of them
	// GContentsTransform moves the contents inside the node: a b c d tx ty (UIKit cuts a symbol's picture to its ink, and places
	// it with this).
	GContentsTransform
	GroupCount
)

// PropsOp sets the property groups named in Groups; only those fields are meaningful.
type PropsOp struct {
	Name              string
	SDF               SDF
	BackgroundFilters []Filter
	Tint              []Tint
	Filters2          []Filter
	Mesh              Mesh
	Filters           []Filter
	Unsupported       []string
	Transform         Mat
	SublayerTransform Mat
	CompositingFilter []Filter
	Backdrop          Backdrop
	Gradient          Gradient
	Replicator        Replicator
	Shape             Shape
	Contents          Contents
	Waits             Contents
	Tile              TileRef
	Timing            NodeTiming
	Portal            Portal
	MaskNode          uint64
	ID                uint64
	HostCtx           uint64
	Flags             uint64
	Groups            uint64
	Shadow            Shadow
	Corners           Corners
	Background        Color
	BorderColor       Color
	Bounds            Rect
	Anchor            [2]float32
	Position          [2]float32
	BorderWidth       float32
	Z                 float32
	Opacity           float32
	ContentsTransform [6]float32
}

// forForm is what a viewer of an older form gets of p: no group it does not have, and a backdrop that is off as one that is not
// shipped.
func (p *PropsOp) forForm(form int) {
	if form >= 2 {
		return
	}
	p.Groups &^= FormGroups
	if p.Backdrop.Flags == BackdropOff {
		p.Backdrop = Backdrop{}
	}
}

// Has reports whether group bit g is set.
func (p *PropsOp) Has(g int) bool { return g >= 0 && g < 64 && p.Groups&(1<<g) != 0 }

// Corners are a node's corner radii: Mode 0 uses Radius, mode 1 uses Radii (rx, ry per corner: TL, TR, BR, BL).
type Corners struct {
	Radii  [8]float32
	Radius float32
	Mode   uint8
	Masked uint8
	Curve  uint8
}

// Shadow group.
type Shadow struct {
	Color   Color
	Opacity float32
	Radius  float32
	DX, DY  float32
	Path    Hash
}

// Contents group. Kind 0 none, 1 image, 2 surface.
type Contents struct {
	SurfaceID uint64
	W         uint64
	H         uint64
	Rect      Rect
	Center    Rect
	Scale     float32
	Hash      Hash
	Kind      uint8
	Format    uint8
	Gravity   uint8
	MinFilter uint8
	MagFilter uint8
	Flags     uint8
}

// Mesh warps a node and what is under it: line i of X (across) or Y (down) goes from [0] to [1], both in the unit square of the
// node's bounds, and what is between two lines is stretched with them. No lines: no mesh.
type Mesh struct{ X, Y [][2]float32 }

// Tint is one contentsTint entry: role 0 A8 tint, 1 multiply.
type Tint struct {
	Role  uint8
	Color Color
}

// Filter is a CA filter by name with typed parameters.
type Filter struct {
	Type   string
	Params []Param
}

// Param is a named value.
type Param struct {
	Value Value
	Name  string
}

// Value is a filter/SDF parameter (5.3).
//
//sumtype:decl
type Value interface{ vtype() uint8 }

// The filter parameter values (5.3).
type (
	// VFloat is one number.
	VFloat float32
	// VFloats is a list of numbers.
	VFloats []float32
	// VColor is a colour.
	VColor Color
	// VHash is an image by hash.
	VHash Hash
	// VString is a string.
	VString string
	// VMat is a matrix.
	VMat Mat
	// VNode is a node id.
	VNode uint64
)

func (VFloat) vtype() uint8  { return 0 }
func (VFloats) vtype() uint8 { return 1 }
func (VColor) vtype() uint8  { return 2 }
func (VHash) vtype() uint8   { return 3 }
func (VString) vtype() uint8 { return 4 }
func (VMat) vtype() uint8    { return 5 }
func (VNode) vtype() uint8   { return 6 }

// Shape group.
type Shape struct {
	Dashes      []float32
	Fill        Color
	Stroke      Color
	LineWidth   float32
	StrokeStart float32
	StrokeEnd   float32
	MiterLimit  float32
	DashPhase   float32
	Path        Hash
	FillRule    uint8
	Cap         uint8
	Join        uint8
}

// GradientStop is a colour at a location.
type GradientStop struct {
	Color    Color
	Location float32
}

// Gradient group.
type Gradient struct {
	Stops []GradientStop
	Start [2]float32
	End   [2]float32
	Type  uint8
}

// NodeTiming is a node's own time space.
type NodeTiming struct {
	BeginTime  float64
	Speed      float32
	TimeOffset float64
}

// TileRef is the tile group.
type TileRef struct {
	TileID uint64
	Space  uint8
	Rect   Rect
}

// Replicator group.
type Replicator struct {
	InstanceTransform Mat
	Count             uint64
	InstanceDelay     float64
	InstanceColor     Color
	Delta             [4]float32
}

// Backdrop group.
type Backdrop struct {
	Group string
	Scale float32
	Flags uint8
}

// Portal group.
type Portal struct {
	Source uint64
	Flags  uint8
}

// SDF group.
type SDF struct {
	Shape  string
	Params []Param
}

// Animation is the common head of 5.4 plus its body.
type Animation struct {
	Body           AnimBody
	KeyPath        string
	BeginTime      float64
	TimeOffset     float64
	Duration       float32
	Speed          float32
	RepeatCount    float32
	RepeatDuration float32
	Flags          uint8
	FillMode       uint8
}

// AnimBody is one animation kind.
//
//sumtype:decl
type AnimBody interface{ animKind() uint8 }

// Animation kinds.
const (
	AnimBasic         uint8 = 0
	AnimKeyframe      uint8 = 1
	AnimSpring        uint8 = 2
	AnimGroup         uint8 = 3
	AnimTransition    uint8 = 4
	AnimMatchProperty uint8 = 5
	AnimMatchMove     uint8 = 6
)

// Basic is from/to/by plus a timing function. A nil AVal is absent.
type Basic struct {
	From, To, By AVal
	Timing       Timing
}

// Keyframe animation.
type Keyframe struct {
	Values       []AVal
	KeyTimes     []float32
	Timings      []Timing
	Path         Hash
	Calc         uint8
	RotationMode uint8
}

// Spring is Basic plus the oscillator.
type Spring struct {
	Basic
	Mass, Stiffness, Damping, InitialVelocity float32
	AllowsOverdamping                         bool
	SettlingDuration                          float32
}

// Group samples its children in its own time.
type Group struct{ Children []Animation }

// Transition (v1 viewers may tile the node).
type Transition struct {
	Type          string
	Subtype       string
	Filter        []Filter
	StartProgress float32
	EndProgress   float32
}

// MatchProperty follows another node's properties.
type MatchProperty struct {
	Keys       []string
	SourceNode uint64
	SourceCtx  uint64
	Flags      uint8
}

// MatchMove follows another node's points.
type MatchMove struct {
	Points     [][2]float32
	SourceNode uint64
	SourceCtx  uint64
	Flags      uint8
}

func (Basic) animKind() uint8         { return AnimBasic }
func (Keyframe) animKind() uint8      { return AnimKeyframe }
func (Spring) animKind() uint8        { return AnimSpring }
func (Group) animKind() uint8         { return AnimGroup }
func (Transition) animKind() uint8    { return AnimTransition }
func (MatchProperty) animKind() uint8 { return AnimMatchProperty }
func (MatchMove) animKind() uint8     { return AnimMatchMove }

// Timing is linear (Cubic false) or a cubic bezier.
type Timing struct {
	Cubic bool
	C     [4]float32
}

// AVal is an animation value (5.4).
//
//sumtype:decl
type AVal interface{ atype() uint8 }

// The animation values (5.4).
type (
	// AFloat is one number.
	AFloat float32
	// AFloats is points, sizes and rects.
	AFloats []float32
	// AColor is a colour.
	AColor Color
	// AMat is a matrix.
	AMat Mat
	// AHash is contents by hash.
	AHash Hash
	// ABool is a flag.
	ABool bool
)

func (AFloat) atype() uint8  { return 0 }
func (AFloats) atype() uint8 { return 1 }
func (AColor) atype() uint8  { return 2 }
func (AMat) atype() uint8    { return 3 }
func (AHash) atype() uint8   { return 4 }
func (ABool) atype() uint8   { return 5 }
