// Package fls1 is the codec of FLS1, the Frostline scene stream (docs/scene/FLS1.md).
//
// The stream starts in DisplayHost, a guest process, so every byte is hostile. Decode bounds every read, caps every size
// and count before it allocates (Limits), refuses non-finite numbers, invalid UTF-8 and non-minimal varints, and returns
// ErrFormat without a partial result. Decoding is lossless: Encode(Decode(b)) == b for every message Decode accepts, which
// is what lets the relay re-frame a validated message instead of trusting the guest's framing.
package fls1

import (
	"errors"
	"fmt"
)

// Version of the format this package speaks. Minor versions only add (docs/scene/FLS1.md, versioning).
const (
	Major = 1
	Minor = 1
)

// TraceMagic opens a trace file (.fls1): magic, u16 LE major, u16 LE minor, then framed messages.
const TraceMagic = "FLS1TRC\x00"

// ErrFormat is every refusal of untrusted bytes. Each refusal also names its class with one of the errors below, so a caller
// can count and report refusals by kind (errors.Is) without parsing text.
var ErrFormat = errors.New("fls1: bad message")

// ErrEncode is a value Encode cannot write (a count past its field, a missing required value). It is this host's bug, never
// a refusal of guest bytes, so it is not an ErrFormat.
var ErrEncode = errors.New("fls1: cannot encode")

// The named refusals. Each wraps ErrFormat.
var (
	ErrTruncated = classErr("truncated")      // a read past the end of the message, or a frame length past the bytes
	ErrCap       = classErr("over a cap")     // a length or count past Limits (the error names the cap and the value)
	ErrVarint    = classErr("bad varint")     // non-minimal, longer than 8 bytes, or past 2^53-1
	ErrNonFinite = classErr("non-finite")     // NaN or an infinity in a float field
	ErrUTF8      = classErr("bad UTF-8")      // a string that is not UTF-8
	ErrTag       = classErr("unknown tag")    // a message tag this version does not know
	ErrOpcode    = classErr("unknown opcode") // an op this version does not know
	ErrGroup     = classErr("unknown group")  // a property group bit this version does not know
	ErrEnum      = classErr("bad enum")       // a value outside its field's set (kind, space, mode, bool, ...)
	ErrShape     = classErr("bad shape")      // fields that disagree (path floats vs verbs, image or display size)
	ErrVersion   = classErr("bad version")    // a major version or trace header this package does not speak
	ErrTrailing  = classErr("trailing bytes") // bytes after the last field, or an appended field of 0 that must be left out
)

type classError struct{ name string }

func (e *classError) Error() string { return "fls1: " + e.name }
func (e *classError) Unwrap() error { return ErrFormat }

func classErr(name string) error { return &classError{name} }

// DecodeError is a refusal with its class, where it happened and what was wrong. errors.Is matches its class and ErrFormat.
type DecodeError struct {
	Class  error // one of the named refusals
	Detail string
	Offset int // byte offset in the message (-1 when it is not about one place)
}

func (e *DecodeError) Error() string {
	if e.Offset < 0 {
		return fmt.Sprintf("%v: %s", e.Class, e.Detail)
	}
	return fmt.Sprintf("%v at byte %d: %s", e.Class, e.Offset, e.Detail)
}

func (e *DecodeError) Unwrap() error { return e.Class }

func formatErr(class error, format string, args ...any) error {
	return &DecodeError{Class: class, Offset: -1, Detail: fmt.Sprintf(format, args...)}
}

// Tag is a message's type byte.
type Tag uint8

// Host → viewer tags (0x10-0x1e), the tap's own tag (0x1f, never on a viewer's wire) and viewer → host tags (0x20-0x2f).
const (
	TagHello    Tag = 0x10
	TagSnapshot Tag = 0x11
	TagCommit   Tag = 0x12
	TagClock    Tag = 0x13
	TagTile     Tag = 0x14
	TagImage    Tag = 0x15
	TagBye      Tag = 0x16
	TagPong     Tag = 0x17
	TagInputAck Tag = 0x18
	TagRawImage Tag = 0x1f

	TagFeatures Tag = 0x20
	TagResync   Tag = 0x21
	TagTouch    Tag = 0x22
	TagKey      Tag = 0x23
	TagText     Tag = 0x24
	TagButton   Tag = 0x25
	TagRotate   Tag = 0x26
	TagPing     Tag = 0x27
)

// Limits are the hard caps. A message past any of them is refused whole. They match the viewer's (web/fls1.js LIMITS).
type Limits struct {
	FrameBytes    int // one message, tag included
	Ops           int // per SNAPSHOT/COMMIT
	Kids          int // per KIDS op
	PathVerbs     int
	Keyframes     int
	ImageSide     uint64
	ImagePixels   uint64
	String        int // bytes
	Filters       int
	Params        int
	Floats        int // a float list (aval, filter value, match-move points)
	GradientStops int
	Dashes        int
	AnimDepth     int
	GroupChildren int
	Unsupported   int
	Replicas      uint64
	// Decoded bounds the memory one decoded message may hold (op structs, child lists, floats, animations), whatever its wire
	// size: a 3-byte PROPS op is an 888-byte struct, so the op count cap alone let 1.4 MB of wire allocate 182 MB.
	Decoded int
}

// DefaultLimits are the caps of v1.
var DefaultLimits = Limits{
	FrameBytes: 16 << 20, Ops: 1 << 18, Kids: 1 << 14, PathVerbs: 1 << 16, Keyframes: 4096, ImageSide: 16384,
	ImagePixels: 64 << 20, String: 4096, Filters: 32, Params: 64, Floats: 4096, GradientStops: 64, Dashes: 64, AnimDepth: 4,
	GroupChildren: 64, Unsupported: 64, Replicas: 1024, Decoded: 96 << 20,
}

// Hash is a content hash: the first 16 bytes of SHA-256 (images: section 6; paths: of their verbs and floats).
type Hash [16]byte

// IsZero reports the all-zero hash, which means "none" where a hash is optional.
func (h Hash) IsZero() bool { return h == Hash{} }

// Color is straight-alpha colour in a named space (section 2).
type Color struct {
	Space      uint8
	R, G, B, A float32
}

// Colour spaces.
const (
	SpaceSRGB       uint8 = 0
	SpaceP3         uint8 = 1
	SpaceExtLinear  uint8 = 2
	SpaceExtSRGB    uint8 = 3
	SpaceUnresolved uint8 = 255
)

// Rect is x, y, w, h.
type Rect [4]float32

// Mat is an affine (6 floats: a b c d tx ty) or a CATransform3D (16 floats, row vectors).
type Mat []float32

// Identity6 is the affine identity.
func Identity6() Mat { return Mat{1, 0, 0, 1, 0, 0} }

// Image formats.
const (
	FormatRGBA8  uint8 = 0 // premultiplied
	FormatA8     uint8 = 1 // coverage
	FormatRGBA16 uint8 = 2 // half floats
)

// BytesPerPixel of an image format.
func BytesPerPixel(format uint8) int {
	switch format {
	case FormatA8:
		return 1
	case FormatRGBA16:
		return 8
	default:
		return 4
	}
}

// Tile codecs.
const (
	CodecPNG  uint8 = 0
	CodecJPEG uint8 = 1
	CodecH264 uint8 = 2
	CodecRaw  uint8 = 3
)

// Feature bits (section 8), in HELLO and FEATURES.
const (
	FeatureScene             uint64 = 1 << 0
	FeatureContinuousCorners uint64 = 1 << 1
	FeatureMasks             uint64 = 1 << 2
	FeatureShapes            uint64 = 1 << 3
	FeatureGradients         uint64 = 1 << 4
	FeatureShadows           uint64 = 1 << 5
	Feature3D                uint64 = 1 << 6
	FeatureGaussianBlur      uint64 = 1 << 7
	FeatureColorMatrix       uint64 = 1 << 8
	FeatureVibrantColor      uint64 = 1 << 9
	FeatureVariableBlur      uint64 = 1 << 10
	FeatureGlass             uint64 = 1 << 11
	FeatureCompositing       uint64 = 1 << 12
	FeatureBackdrop          uint64 = 1 << 13
	FeaturePortals           uint64 = 1 << 14
	FeatureReplicators       uint64 = 1 << 15
	FeatureH264Tiles         uint64 = 1 << 16
	FeatureMatchAnimations   uint64 = 1 << 17
	FeatureKeyframePaths     uint64 = 1 << 18
)

// Input bits (HELLO's inputs, v1.1): what the host relays to the device.
const (
	InputTouch      uint64 = 1 << 0
	InputMultiTouch uint64 = 1 << 1
	InputKey        uint64 = 1 << 2
	InputText       uint64 = 1 << 3
	InputButton     uint64 = 1 << 4
	InputRotate     uint64 = 1 << 5
)
