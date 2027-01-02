package wire

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"strconv"
	"unicode/utf8"

	"frostline/domain/lazyre"
)

// Direction says which side sent a frame. A decoder accepts only the frame types of its direction.
type Direction int

// The two directions.
const (
	FromClient Direction = iota
	FromServer
)

// kind is the JSON type a member must have, checked on the raw value before encoding/json sees it (which would coerce a
// null string to "", or a number array to a byte slice).
type kind int

const (
	kString kind = iota // a JSON string
	kInt                // an integer literal: no fraction, no exponent
	kBool               // true or false
	kObject             // any JSON object
	kAny                // any JSON value but null
	kB64                // a string of padded standard base64, spelled without escapes
	kStrMap             // an object whose values are strings
	kNested             // an object of the member's shape
	kList               // an array of objects of the member's shape
)

// member is one member's rule. explicit: when the member is present it must carry a value its omission does not mean
// (a non-empty string, a positive integer, true), so that an optional member has one spelling only.
type member struct {
	sub      *shape
	kind     kind
	explicit bool
}

// shape is the exact member set of a JSON object: every required member present, nothing else, no member null, each
// member of its kind. Member names match byte for byte (encoding/json alone would match case-insensitively).
type shape struct {
	req map[string]member
	opt map[string]member
}

func m(k kind) member                { return member{kind: k} }
func explicit(k kind) member         { return member{kind: k, explicit: true} }
func nested(k kind, s *shape) member { return member{kind: k, sub: s} }

var (
	shapeTTY    = &shape{req: map[string]member{"stdout": m(kBool), "stderr": m(kBool), "cols": m(kInt)}}
	shapeFD     = &shape{req: map[string]member{"name": m(kString), "kind": m(kString)}}
	shapeTiming = &shape{req: map[string]member{"dispatch_ns": m(kInt), "device_ns": m(kInt)}, opt: map[string]member{"stages_ns": m(kObject)}}
	shapeError  = &shape{req: map[string]member{"code": m(kString), "message": m(kString)},
		opt: map[string]member{"phase": explicit(kString), "effect": explicit(kString), "data": m(kObject)}}
	reInt = lazyre.New(`^-?(0|[1-9][0-9]*)$`)
)

// b64Alphabet marks the bytes of standard base64, without the pad.
var b64Alphabet = func() (a [256]bool) {
	for _, c := range []byte("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/") {
		a[c] = true
	}
	return a
}()

// isB64 reports whether v is a JSON string of padded standard base64 spelled without escapes: whole groups of four, the
// last of which may end in "=" or "==". It is the language of `^"([A-Za-z0-9+/]{4})*([A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?"$`
// in one pass; every stdin, output and chunk byte crosses it twice, and a regexp machine cost 30-50 times the bytes.
func isB64(v []byte) bool {
	if len(v) < 2 || v[0] != '"' || v[len(v)-1] != '"' {
		return false
	}
	s := v[1 : len(v)-1]
	if len(s)%4 != 0 {
		return false
	}
	if n := len(s); n > 0 && s[n-1] == '=' { // n >= 4 here
		s = s[:n-1]
		if s[n-2] == '=' {
			s = s[:n-2]
		}
	}
	for _, c := range s {
		if !b64Alphabet[c] {
			return false
		}
	}
	return true
}

// typed is a frame shape: its "t" member and the given ones, all required.
func typed(fields map[string]member) *shape {
	fields["t"] = m(kString)
	return &shape{req: fields}
}

type spec struct {
	shape *shape
	new   func() Frame
	dir   Direction
	max   int
	fds   bool
}

// table is the frame grammar: one row per type.
var table = map[Type]spec{
	TCall: {dir: FromClient, fds: true, max: MaxRequest, new: func() Frame { return &Call{} }, shape: &shape{
		req: map[string]member{"t": m(kString), "v": m(kInt), "id": m(kString), "verb": m(kString), "args": m(kObject),
			"reply": m(kString), "output": m(kString), "tty": nested(kNested, shapeTTY), "env": m(kStrMap),
			"cwd": m(kString), "fds": nested(kList, shapeFD)},
		opt: map[string]member{"device": explicit(kString), "deadline_ms": explicit(kInt), "run_owner_only": explicit(kBool), "pinned": explicit(kBool), "session": explicit(kString), "device_key": explicit(kString), "solo": explicit(kBool), "origin": explicit(kString), "flow_env": explicit(kStrMap), "launch_secrets": explicit(kStrMap)},
	}},
	TStdin:    {dir: FromClient, max: MaxFrame, new: func() Frame { return &Stdin{} }, shape: typed(map[string]member{"b64": m(kB64)})},
	TStdinEOF: {dir: FromClient, max: MaxFrame, new: func() Frame { return &StdinEOF{} }, shape: typed(map[string]member{})},
	TCancel:   {dir: FromClient, max: MaxFrame, new: func() Frame { return &Cancel{} }, shape: typed(map[string]member{"reason": m(kString)})},
	TAccepted: {dir: FromServer, max: MaxFrame, new: func() Frame { return &Accepted{} }, shape: typed(map[string]member{"call": m(kString)})},
	TOut:      {dir: FromServer, max: MaxFrame, new: func() Frame { return &Out{} }, shape: typed(map[string]member{"b64": m(kB64)})},
	TErr:      {dir: FromServer, max: MaxFrame, new: func() Frame { return &Err{} }, shape: typed(map[string]member{"b64": m(kB64)})},
	TEvent: {dir: FromServer, max: MaxFrame, new: func() Frame { return &Event{} }, shape: &shape{
		req: map[string]member{"t": m(kString), "kind": m(kString)}, opt: map[string]member{"data": m(kObject)}}},
	TArtifact: {dir: FromServer, fds: true, max: MaxFrame, new: func() Frame { return &Artifact{} }, shape: &shape{
		req: map[string]member{"t": m(kString), "name": m(kString), "kind": m(kString), "size": m(kInt), "mode": m(kInt)},
		opt: map[string]member{"out": m(kString)}}},
	TChunk: {dir: FromServer, max: MaxFrame, new: func() Frame { return &Chunk{} }, shape: typed(map[string]member{"b64": m(kB64)})},
	TExit: {dir: FromServer, max: MaxFrame, new: func() Frame { return &Exit{} }, shape: &shape{
		req: map[string]member{"t": m(kString), "code": m(kInt), "timing": nested(kNested, shapeTiming)},
		opt: map[string]member{"result": m(kAny), "error": nested(kNested, shapeError)},
	}},
}

func (s *shape) match(raw json.RawMessage) error {
	var members map[string]json.RawMessage
	if !isObject(raw) || json.Unmarshal(raw, &members) != nil {
		return refuse("expected a JSON object")
	}
	for k := range s.req {
		if _, ok := members[k]; !ok {
			return refuse("missing member " + strconv.Quote(k))
		}
	}
	for k, v := range members {
		rule, ok := s.req[k]
		if !ok {
			if rule, ok = s.opt[k]; !ok {
				return refuse("unknown member " + strconv.Quote(k))
			}
		}
		if err := rule.check(k, bytes.TrimSpace(v)); err != nil {
			return err
		}
	}
	return nil
}

func (r member) check(name string, v []byte) error {
	bad := func(what string) error { return refuse("member " + strconv.Quote(name) + " must be " + what) }
	if len(v) == 0 || string(v) == "null" {
		return refuse("null member " + strconv.Quote(name))
	}
	switch r.kind {
	case kString:
		if v[0] != '"' || (r.explicit && string(v) == `""`) {
			return bad("a non-empty string")
		}
	case kInt:
		if !reInt.Match(v) || (r.explicit && (v[0] == '-' || string(v) == "0")) {
			return bad("a positive integer")
		}
	case kBool:
		if string(v) != "true" && (r.explicit || string(v) != "false") {
			return bad("true")
		}
	case kObject:
		if v[0] != '{' {
			return bad("an object")
		}
	case kAny:
	case kB64:
		if !isB64(v) {
			return bad("padded base64")
		}
	case kStrMap:
		var vals map[string]json.RawMessage
		if v[0] != '{' || json.Unmarshal(v, &vals) != nil {
			return bad("an object of strings")
		}
		if r.explicit && len(vals) == 0 {
			return bad("a non-empty object of strings")
		}
		for _, x := range vals {
			if x = bytes.TrimSpace(x); len(x) == 0 || x[0] != '"' {
				return bad("an object of strings")
			}
		}
	case kNested:
		return r.sub.match(v)
	case kList:
		var items []json.RawMessage
		if v[0] != '[' || json.Unmarshal(v, &items) != nil {
			return bad("an array")
		}
		for _, item := range items {
			if err := r.sub.match(item); err != nil {
				return err
			}
		}
	}
	return nil
}

// Decode parses one frame payload (without its length prefix) sent from dir.
func Decode(dir Direction, payload []byte) (Frame, error) {
	if len(payload) == 0 || len(payload) > MaxFrame {
		return nil, refuse("frame exceeds size limit")
	}
	if err := Validate(payload); err != nil {
		return nil, err
	}
	var head struct {
		T Type `json:"t"`
	}
	if !isObject(payload) || json.Unmarshal(payload, &head) != nil {
		return nil, refuse("frame must be an object with a string \"t\"")
	}
	row, ok := table[head.T]
	if !ok || row.dir != dir {
		return nil, refuse("unexpected frame type " + strconv.Quote(string(head.T)))
	}
	if len(payload) > row.max {
		return nil, refuse("frame exceeds size limit")
	}
	if err := row.shape.match(payload); err != nil {
		return nil, err
	}
	f := row.new()
	if err := json.Unmarshal(payload, f); err != nil {
		return nil, refuse("invalid member type: " + err.Error())
	}
	f, ok = deref(f)
	if !ok {
		return nil, refuse("unknown frame type")
	}
	if err := f.check(); err != nil {
		return nil, err
	}
	return f, nil
}

// deref turns the decoder's pointer back into the frame value the union holds.
func deref(f Frame) (Frame, bool) {
	switch v := f.(type) {
	case *Call:
		return *v, true
	case *Stdin:
		return *v, true
	case *StdinEOF:
		return *v, true
	case *Cancel:
		return *v, true
	case *Accepted:
		return *v, true
	case *Out:
		return *v, true
	case *Err:
		return *v, true
	case *Event:
		return *v, true
	case *Artifact:
		return *v, true
	case *Chunk:
		return *v, true
	case *Exit:
		return *v, true
	}
	return nil, false
}

// Encode renders a frame's payload: compact JSON, "t" first, ASCII only (non-ASCII as \u escapes, as Python's
// json.dumps(ensure_ascii=True) writes them), no HTML escaping. It refuses a frame that its own decoder would refuse.
func Encode(f Frame) ([]byte, error) {
	f = normalized(f)
	if err := f.check(); err != nil {
		return nil, err
	}
	var body bytes.Buffer
	enc := json.NewEncoder(&body)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(f); err != nil {
		return nil, refuse("invalid JSON payload")
	}
	b := bytes.TrimSuffix(body.Bytes(), []byte("\n"))
	out := make([]byte, 0, len(b)+16)
	out = append(out, `{"t":`...)
	out = strconv.AppendQuote(out, string(f.Type()))
	if len(b) > 2 {
		out = append(out, ',')
	}
	out = asciiEscape(out, b[1:])
	if len(out) > table[f.Type()].max {
		return nil, refuse("frame exceeds size limit")
	}
	// The producer applies the receiver's rules to the bytes it is about to send (raw members included).
	if _, err := Decode(table[f.Type()].dir, out); err != nil {
		return nil, err
	}
	return out, nil
}

// normalized gives absent collections and byte chunks their empty encodings (never null).
func normalized(f Frame) Frame {
	switch v := f.(type) {
	case Call:
		if v.Env == nil {
			v.Env = map[string]string{}
		}
		if v.FDs == nil {
			v.FDs = []FDSpec{}
		}
		return v
	case Stdin:
		if v.B64 == nil {
			v.B64 = []byte{}
		}
		return v
	case Out:
		if v.B64 == nil {
			v.B64 = []byte{}
		}
		return v
	case Err:
		if v.B64 == nil {
			v.B64 = []byte{}
		}
		return v
	case Chunk:
		if v.B64 == nil {
			v.B64 = []byte{}
		}
		return v
	default:
		return f
	}
}

func asciiEscape(dst, b []byte) []byte {
	const hex = "0123456789abcdef"
	u := func(r rune) {
		dst = append(dst, '\\', 'u', hex[r>>12&15], hex[r>>8&15], hex[r>>4&15], hex[r&15])
	}
	for len(b) > 0 {
		if b[0] < 0x7f { // Python's ensure_ascii escapes everything outside ' '..'~', DEL included
			dst = append(dst, b[0])
			b = b[1:]
			continue
		}
		if b[0] == 0x7f {
			u(0x7f)
			b = b[1:]
			continue
		}
		r, n := utf8.DecodeRune(b)
		b = b[n:]
		if r > 0xFFFF {
			r -= 0x10000
			u(0xD800 + (r>>10)&0x3FF)
			u(0xDC00 + r&0x3FF)
		} else {
			u(r)
		}
	}
	return dst
}

// AppendFrame appends the length-prefixed frame to dst.
func AppendFrame(dst []byte, f Frame) ([]byte, error) {
	payload, err := Encode(f)
	if err != nil {
		return dst, err
	}
	dst = binary.BigEndian.AppendUint32(dst, uint32(len(payload))) //nolint:gosec // Encode caps payloads at MaxFrame

	return append(dst, payload...), nil
}

// ReadFrame reads one length-prefixed frame from a byte stream that carries no descriptors (HTTPS bodies, pipes, tests).
// The length is checked against the cap before the body is read or allocated.
func ReadFrame(r io.Reader, dir Direction, first bool) (Frame, error) {
	var hdr [4]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		if errors.Is(err, io.EOF) {
			return nil, err // a clean end between frames
		}
		return nil, incomplete(err)
	}
	n := binary.BigEndian.Uint32(hdr[:])
	if err := checkLength(n, dir, first); err != nil {
		return nil, err
	}
	payload := make([]byte, n)
	if _, err := io.ReadFull(r, payload); err != nil {
		return nil, incomplete(err)
	}
	f, err := Decode(dir, payload)
	if err != nil {
		return nil, err
	}
	if err := order(f, dir, first); err != nil {
		return nil, err
	}
	return f, nil
}

// incomplete is a frame that ended early. A transport timeout or cancellation keeps its identity (errors.Is still finds
// os.ErrDeadlineExceeded or context.Canceled) beside ErrProtocol.
func incomplete(err error) error {
	if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
		return refuse("incomplete frame")
	}
	return errors.Join(refuse("incomplete frame"), err)
}

func checkLength(n uint32, dir Direction, first bool) error {
	limit := uint32(MaxFrame)
	if dir == FromClient && first {
		limit = MaxRequest
	}
	if n == 0 || n > limit {
		return refuse("frame exceeds size limit")
	}
	return nil
}

// order enforces the one rule of frame order the decoder can see alone: a client's first frame is its call, and only its
// first frame is.
func order(f Frame, dir Direction, first bool) error {
	if dir == FromClient && first != (f.Type() == TCall) {
		return refuse("the call must be the first and only call frame")
	}
	return nil
}
