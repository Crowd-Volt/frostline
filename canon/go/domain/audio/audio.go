// Package audio reads the device's audio capture: frostline_audio.py's stats and copy (lab 2 C109). DisplayHost's audiohald writes
// /frames/audio/device.wav and device.json. device.wav is 16-bit stereo PCM on the device clock: file frame n is device time
// n / rate after the epoch, which device.json gives on the device's mach_absolute_time, CLOCK_MONOTONIC and CLOCK_REALTIME.
// Nothing here resamples or retimes the audio.
package audio

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"math"

	"frostline/domain/observe"
)

// MaxRate is the highest sample rate a capture is read at.
const MaxRate = 384000

// Header is the size of the WAV header the capture writes.
const Header = 44

// Meta is device.json: the capture's rate, its counters and its epoch on the three clocks. A missing key is null.
type Meta struct {
	Raw  map[string]json.RawMessage
	Rate int64
}

// ParseMeta reads device.json; a file that is not one JSON object is an empty one, as Python's meta() has it.
func ParseMeta(data []byte) Meta {
	m := Meta{Raw: map[string]json.RawMessage{}, Rate: 48000}
	var raw map[string]json.RawMessage
	if json.Unmarshal(data, &raw) != nil || raw == nil {
		return m
	}
	m.Raw = raw
	var rate float64
	if json.Unmarshal(raw["rate"], &rate) == nil && rate >= 1 && rate <= MaxRate {
		m.Rate = int64(rate)
	}
	return m
}

// Get is a key of device.json, null when it is not there.
func (m Meta) Get(key string) json.RawMessage {
	if v, ok := m.Raw[key]; ok {
		return v
	}
	return json.RawMessage("null")
}

// Epoch is the capture's start on a clock of device.json's epoch ("monotonic_ns", "realtime_ns"), in ns.
func (m Meta) Epoch(clock string) (int64, bool) {
	var epoch map[string]json.RawMessage // the epoch also holds a timebase, which is a list
	if json.Unmarshal(m.Get("epoch"), &epoch) != nil {
		return 0, false
	}
	var v float64
	if json.Unmarshal(epoch[clock], &v) != nil {
		return 0, false
	}
	return int64(v), true
}

// Frames is the number of stereo frames a file of size bytes holds, and the rate.
func (m Meta) Frames(size int64) (frames, rate int64) {
	return max(0, (size-Header)/4), m.Rate
}

// WindowRow is one window of the mix.
type WindowRow struct {
	RMSDBFS *float64
	T       float64
	RMS     float64
	Peak    float64
	// First says the row is the first window, whose time Python leaves the integer 0 (t += window makes the others floats).
	First bool
}

// Stats is the per-window RMS and peak of the mix, both channels together; a window is silent when its RMS is below silenceDBFS.
type Stats struct {
	Meta      Meta
	Path      string
	Rows      []WindowRow
	Window    float64
	Frames    int64
	Rate      int64
	NonSilent int
	RMSMax    float64
	PeakMax   float64
}

// Measure reads the capture in windows. read is the file as a ReaderAt of size bytes.
func Measure(read io.ReaderAt, size int64, meta Meta, window, silenceDBFS float64, path string) (*Stats, error) {
	n, rate := meta.Frames(size)
	per := min(max(1, int64(float64(rate)*window)), max(1, n))
	st := &Stats{Meta: meta, Path: path, Window: window, Frames: n, Rate: rate}
	buf := make([]byte, per*4)
	t := 0.0
	offset := int64(Header)
	for offset < size {
		got, err := read.ReadAt(buf, offset)
		if got < 4 {
			if err != nil && err != io.EOF { //nolint:errorlint // io.ReaderAt reports the end as io.EOF itself
				return nil, fmt.Errorf("read the audio capture: %w", err)
			}
			break
		}
		offset += int64(got)
		k := got / 2
		var ss float64
		var pk int
		for i := range k {
			v := int(int16(binary.LittleEndian.Uint16(buf[i*2:]))) //nolint:gosec // a PCM sample: the same 16 bits, signed
			ss += float64(v * v)
			if v < 0 {
				v = -v
			}
			pk = max(pk, v)
		}
		rms := math.Sqrt(ss/float64(k)) / 32768.0
		peak := float64(pk) / 32768.0
		row := WindowRow{T: t, First: len(st.Rows) == 0, RMS: observe.Round(rms, 5), Peak: observe.Round(peak, 5)}
		if rms > 0 {
			d := observe.Round(20*math.Log10(rms), 1)
			row.RMSDBFS = &d
			if d > silenceDBFS {
				st.NonSilent++
			}
		}
		st.RMSMax, st.PeakMax = math.Max(st.RMSMax, row.RMS), math.Max(st.PeakMax, row.Peak)
		st.Rows = append(st.Rows, row)
		t += window
		if got < len(buf) {
			break
		}
	}
	return st, nil
}

// WAVHeader is the 44 bytes of a standalone WAV of n stereo 16-bit frames at rate.
func WAVHeader(n, rate int64) []byte {
	var b bytes.Buffer
	b.WriteString("RIFF")
	_ = binary.Write(&b, binary.LittleEndian, uint32(36+n*4)) //nolint:gosec // a capture is far under 4 GiB (the header is 32 bits)
	b.WriteString("WAVEfmt ")
	_ = binary.Write(&b, binary.LittleEndian, struct {
		Size             uint32
		Format, Channels uint16
		Rate, ByteRate   uint32
		Block, Bits      uint16
	}{16, 1, 2, uint32(rate), uint32(rate * 4), 4, 16}) //nolint:gosec // rate is at most MaxRate
	b.WriteString("data")
	_ = binary.Write(&b, binary.LittleEndian, uint32(n*4)) //nolint:gosec // a capture is far under 4 GiB (the header is 32 bits)
	return b.Bytes()
}
