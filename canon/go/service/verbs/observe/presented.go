package observeverbs

import (
	"bytes"
	"compress/flate"
	"encoding/json"
)

// PresentedFrame is the RGBA frame a look hands the Code Mode broker (look --remember-frame), sent as raw deflate at level 1 in
// base64: a screen of mostly flat colour is about 30 KB, not 1.9 MB of JSON. MEASURED on a lab 12-16: 2 ms to deflate a 402x874
// frame, and about 65 ms less per in-run look.
type PresentedFrame []byte

// MarshalJSON is the frame deflated, as a JSON base64 string.
func (f PresentedFrame) MarshalJSON() ([]byte, error) {
	var packed bytes.Buffer
	writer, err := flate.NewWriter(&packed, flate.BestSpeed)
	if err != nil {
		return nil, err
	}
	if _, err := writer.Write(f); err != nil {
		return nil, err
	}
	if err := writer.Close(); err != nil {
		return nil, err
	}
	return json.Marshal(packed.Bytes())
}
