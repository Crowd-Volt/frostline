package inputverbs

import (
	"bytes"
	"encoding/json"
	"errors"
	"math"
)

const (
	maxFingerSamples = 4096
	maxGestureSpanMS = 600000
)

var errGesture = errors.New("invalid gesture: require 1–5 fingers, 2–4096 finite ordered samples per finger, frame_ms from 4 to 1000 and duration up to 600 seconds")

func validateGesture(raw []byte) error {
	raw = bytes.TrimSpace(raw)
	if !json.Valid(raw) {
		return errGesture
	}
	if raw[0] == '{' {
		var document map[string]json.RawMessage
		if json.Unmarshal(raw, &document) != nil {
			return errGesture
		}
		if value, ok := document["frame_ms"]; ok {
			var interval float64
			if json.Unmarshal(value, &interval) != nil || interval < 4 || interval > 1000 || math.Trunc(interval) != interval {
				return errGesture
			}
		}
		raw = document["fingers"]
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	if !gestureDelimiter(dec, '[') {
		return errGesture
	}
	start, end := math.Inf(1), math.Inf(-1)
	fingers := 0
	for dec.More() {
		fingers++
		if fingers > 5 {
			return errGesture
		}
		first, last, err := gestureFinger(dec)
		if err != nil {
			return err
		}
		start, end = min(start, first), max(end, last)
	}
	if fingers == 0 || end-start > maxGestureSpanMS || !gestureDelimiter(dec, ']') {
		return errGesture
	}
	return nil
}

func gestureDelimiter(dec *json.Decoder, delimiter json.Delim) bool {
	tok, err := dec.Token()
	return err == nil && tok == delimiter
}

func gestureFinger(dec *json.Decoder) (float64, float64, error) {
	if !gestureDelimiter(dec, '[') {
		return 0, 0, errGesture
	}
	count := 0
	first, last := 0.0, math.Inf(-1)
	for dec.More() {
		count++
		if count > maxFingerSamples {
			return 0, 0, errGesture
		}
		at, ok := gestureSample(dec)
		if !ok || at < last {
			return 0, 0, errGesture
		}
		if count == 1 {
			first = at
		}
		last = at
	}
	if count < 2 || !gestureDelimiter(dec, ']') {
		return 0, 0, errGesture
	}
	return first, last, nil
}

func gestureSample(dec *json.Decoder) (float64, bool) {
	if !gestureDelimiter(dec, '[') {
		return 0, false
	}
	var at float64
	for i := range 3 {
		token, err := dec.Token()
		n, ok := token.(float64)
		if err != nil || !ok || math.IsNaN(n) || math.IsInf(n, 0) {
			return 0, false
		}
		if i == 0 {
			at = n
		}
	}
	return at, gestureDelimiter(dec, ']')
}
