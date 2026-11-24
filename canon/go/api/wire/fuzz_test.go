//go:build linux

package wire

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

// FuzzDecode: no input panics the decoder, and every accepted frame re-encodes to bytes that decode to the same frame.
// Run: go test ./api/wire -run '^$' -fuzz FuzzDecode -fuzztime 10m
func FuzzDecode(f *testing.F) {
	for _, fr := range allFrames() {
		b, _ := Encode(fr)
		f.Add(b)
	}
	if raw, err := os.ReadFile(filepath.Join("testdata", "ctrl_sock_vectors.json")); err == nil {
		var vf vectorFile
		if json.Unmarshal(raw, &vf) != nil {
			f.Fatal("vectors")
		}
		for _, v := range vf.Vectors {
			if b, err := hex.DecodeString(v.Frame); err == nil && len(b) > 4 {
				f.Add(b[4:])
			}
		}
	}
	f.Fuzz(func(t *testing.T, payload []byte) {
		for _, dir := range []Direction{FromClient, FromServer} {
			fr, err := Decode(dir, payload)
			if err != nil {
				continue
			}
			again, err := Encode(fr)
			if err != nil {
				t.Fatalf("accepted frame does not encode: %v\n%q", err, payload)
			}
			back, err := Decode(dir, again)
			if err != nil {
				t.Fatalf("re-encoded frame refused: %v\n%q\n%q", err, payload, again)
			}
			if !reflect.DeepEqual(canon(back), canon(fr)) {
				t.Fatalf("round trip changed the frame\n%#v\n%#v", fr, back)
			}
		}
		_ = Validate(payload) // must not panic
	})
}

// canon replaces raw JSON members by their parsed value re-encoded, so spellings (whitespace, escaped or literal
// Unicode) do not count; numbers keep their literal precision.
func canon(f Frame) Frame {
	compact := func(r json.RawMessage) json.RawMessage {
		if r == nil {
			return nil
		}
		dec := json.NewDecoder(bytes.NewReader(r))
		dec.UseNumber()
		var v any
		if dec.Decode(&v) != nil {
			return r
		}
		b, err := json.Marshal(v)
		if err != nil {
			return r
		}
		return b
	}
	switch v := f.(type) {
	case Call:
		v.Args = compact(v.Args)
		if v.Env == nil {
			v.Env = map[string]string{}
		}
		if v.FDs == nil {
			v.FDs = []FDSpec{}
		}
		return v
	case Event:
		v.Data = compact(v.Data)
		return v
	case Exit:
		v.Result = compact(v.Result)
		if v.Error != nil {
			e := *v.Error
			e.Data = compact(e.Data)
			v.Error = &e
		}
		return v
	default:
		return normalize(f)
	}
}

// fragments serves its bytes in pieces of a fixed size, as a stream socket may.
type fragments struct {
	b    []byte
	size int
}

func (r *fragments) Read(p []byte) (int, error) {
	if len(r.b) == 0 {
		return 0, io.EOF
	}
	n := copy(p[:min(len(p), r.size)], r.b)
	r.b = r.b[n:]
	return n, nil
}

// FuzzReadFrame starts at the length prefix: a stream read whole and in fragments must give the same frame or a refusal
// both ways, and every accepted frame re-encodes to one that parses to the same value.
// Run: go test ./api/wire -run '^$' -fuzz FuzzReadFrame -fuzztime 10m
func FuzzReadFrame(f *testing.F) {
	for _, fr := range allFrames() {
		b, err := AppendFrame([]byte{}, fr)
		if err != nil {
			f.Fatal(err)
		}
		f.Add(b, uint8(1), fr.Type() == TCall)
		f.Add(b, uint8(3), fr.Type() == TCall)
	}
	f.Add([]byte{0, 1, 0, 1}, uint8(2), true)
	f.Fuzz(func(t *testing.T, stream []byte, size uint8, first bool) {
		for _, dir := range []Direction{FromClient, FromServer} {
			whole, werr := ReadFrame(bytes.NewReader(stream), dir, first)
			piece, perr := ReadFrame(&fragments{b: stream, size: int(size%7) + 1}, dir, first)
			if (werr == nil) != (perr == nil) {
				t.Fatalf("fragmented read differs: %v vs %v", werr, perr)
			}
			if werr != nil {
				continue
			}
			if !reflect.DeepEqual(canon(whole), canon(piece)) {
				t.Fatal("fragmented read gave another frame")
			}
			again, err := Encode(whole)
			if err != nil {
				t.Fatalf("accepted frame does not encode: %v", err)
			}
			back, err := Decode(dir, again)
			if err != nil || !reflect.DeepEqual(canon(back), canon(whole)) {
				t.Fatalf("round trip changed the frame: %v", err)
			}
		}
	})
}
