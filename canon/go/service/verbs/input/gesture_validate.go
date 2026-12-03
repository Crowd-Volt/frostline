package inputverbs

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"math"

	"frostline/domain/gesture"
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
		first, last, err := gestureFinger(dec, fingers)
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

// gestureFinger reads one finger's samples and answers its first and last time. A refusal names the finger and the sample,
// both counted from 1.
func gestureFinger(dec *json.Decoder, finger int) (float64, float64, error) {
	whole := fmt.Errorf("%w (finger %d)", errGesture, finger)
	if !gestureDelimiter(dec, '[') {
		return 0, 0, whole
	}
	count := 0
	first, last := 0.0, math.Inf(-1)
	for dec.More() {
		count++
		var raw json.RawMessage
		err := dec.Decode(&raw)
		sample, ok := gesture.ParseSample(raw)
		if count > maxFingerSamples || err != nil || !ok || sample.TMS < last {
			return 0, 0, fmt.Errorf("%w (sample %d of finger %d)", errGesture, count, finger)
		}
		if count == 1 {
			first = sample.TMS
		}
		last = sample.TMS
	}
	if count < 2 || !gestureDelimiter(dec, ']') {
		return 0, 0, whole
	}
	return first, last, nil
}
