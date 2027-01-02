package ports

import (
	"bytes"
	"context"
	"encoding/json"
	"math"
	"time"

	"frostline/domain/model"
	"frostline/domain/nextstep"
)

// Aliveness is what can be told of a device's runner: it holds an exclusive lock on its time page for its whole life.
type Aliveness int

// The three answers of ClockControl.Alive.
const (
	AliveUnknown Aliveness = iota
	AliveYes
	AliveNo
)

// ControlRef names one launch's host-owned control folder, where the runtime and the host keep the device clock's records. The
// folder is the runtime's: only adapters/pyruntime opens it.
type ControlRef struct {
	Root      string // the state folder
	Launch    string // the launch's run folder name ("" is no launch)
	UID       uint32 // the host user: the only owner of anything in the folder that counts
	TimeScale model.TimeScale
}

// DeviceClock maps a device's CLOCK_MONOTONIC time onto the host's. The zero value cannot map: nothing may be concluded from
// comparing a device time with a host time.
type DeviceClock struct {
	rate      int64
	host, app int64
}

// HostClock is the mapping of a device whose clock is the host's.
func HostClock() DeviceClock { return DeviceClock{rate: 1} }

// SegmentClock is the mapping device = app + (host time - host) / rate.
func SegmentClock(rate int64, host, app model.MonotonicNS) DeviceClock {
	return DeviceClock{rate: rate, host: int64(host), app: int64(app)}
}

// Rate is how many host nanoseconds one device nanosecond takes: 0 when the mapping is unknown.
func (c DeviceClock) Rate() int64 { return c.rate }

// HostTime maps a device time. ok is false when the mapping is unknown or the result is not a time.
func (c DeviceClock) HostTime(at model.MonotonicNS) (model.MonotonicNS, bool) {
	if c.rate < 1 || at < 0 {
		return 0, false
	}
	delta := int64(at) - c.app // both are non-negative, so this cannot overflow
	if delta > math.MaxInt64/c.rate || delta < -math.MaxInt64/c.rate {
		return 0, false
	}
	delta *= c.rate
	if delta > 0 && c.host > math.MaxInt64-delta || c.host+delta < 0 {
		return 0, false
	}
	return model.MonotonicNS(c.host + delta), true
}

// DeviceTime maps a host time onto the device clock, the inverse of HostTime. ok is false when the mapping is unknown or the result
// is not a time.
func (c DeviceClock) DeviceTime(at model.MonotonicNS) (model.MonotonicNS, bool) {
	if c.rate < 1 || at < 0 {
		return 0, false
	}
	device := c.app + (int64(at)-c.host)/c.rate // both host times are non-negative, so the difference cannot overflow
	if device < 0 {
		return 0, false
	}
	return model.MonotonicNS(device), true
}

// Hold is the freeze or take that holds the device clock, as a queued input's reply names it. Its fields are empty when only the
// hold is known.
type Hold struct {
	ID    string          `json:"id"`
	State string          `json:"state"`
	Step  json.RawMessage `json:"step"`
}

// ClockReads is the device clock as the host reads it, without a call to the device (the observer cannot answer while a freeze
// holds the clock).
type ClockReads interface {
	// Held says a frame-step take or a freeze holds the clock now, and which. It is conservative: a record or a runner it cannot read
	// or tell counts as a hold.
	Held(ref ControlRef) (Hold, bool)
	// Map is how the device clock maps onto the host's now; the zero DeviceClock when nothing may be concluded.
	Map(ref ControlRef) DeviceClock
}

// ClockDoc is a JSON object the runner wrote: its fields, and the text as written (the answers that carry it whole keep its order).
// A nil doc is a file that was not there or not an object; its methods answer as an empty one.
type ClockDoc struct {
	Fields map[string]json.RawMessage
	Raw    json.RawMessage
}

// ParseClockDoc reads a runner's document: nil when it is not a JSON object.
func ParseClockDoc(data []byte) *ClockDoc {
	d := &ClockDoc{Raw: bytes.TrimSpace(data)}
	if json.Unmarshal(data, &d.Fields) != nil || d.Fields == nil {
		return nil
	}
	return d
}

// Str is a string field ("" for none or another kind).
func (d *ClockDoc) Str(key string) string {
	var s string
	if d != nil {
		_ = json.Unmarshal(d.Fields[key], &s)
	}
	return s
}

// Get is a field as written; null when absent.
func (d *ClockDoc) Get(key string) json.RawMessage {
	if d != nil {
		if v, ok := d.Fields[key]; ok && len(v) > 0 {
			return v
		}
	}
	return json.RawMessage("null")
}

// ClockField is one named value a fault carries, in the order it is reported.
type ClockField struct {
	Key   string
	Value json.RawMessage
}

// ClockFault is a refusal or failure of a clock command: the class the verb answers with, its words and the fields beside them.
type ClockFault struct {
	Kind    string
	Message string
	Fields  []ClockField
}

func (f *ClockFault) Error() string { return f.Kind + ": " + f.Message }

// ClockUnavailable is why a device cannot be frozen and stepped, and what to do.
type ClockUnavailable struct {
	Why  string
	Step nextstep.Step
	// CoreLacks says the pinned core does not declare live-time-page (D251): the kit must be updated.
	CoreLacks bool
}

// ScaleNative asks for pictures at the scale the app draws at.
const ScaleNative = 0

// ClockControl is one device's clock control for one call: freeze, step and resume it, and read what holds it. The control folder is
// pinned when the clock is opened and closed with it; nothing the device wrote is read.
type ClockControl interface {
	// Unavailable says why this device cannot be frozen and stepped; nil when it can.
	Unavailable(ctx context.Context) *ClockUnavailable
	// Alive says whether the runner lives.
	Alive() Aliveness
	// RunnerGone is the fault of a command whose runner died: what its warden gave back.
	RunnerGone(what string) *ClockFault
	// Hold is the status of the freeze or take that holds the clock now.
	Hold() (*ClockDoc, bool)
	// Unknown is the runner's last word on the clock when it is not plainly live: its reason.
	Unknown() (json.RawMessage, bool)
	// Freeze asks the runner to freeze at hz (idle: it resumes by itself after idle seconds) and returns once it holds the clock.
	Freeze(ctx context.Context, hz, idle int) (id string, status *ClockDoc, err *ClockFault)
	// Step asks the freeze held for n frames (saved at scale: 1 the presented frame, 2 or 3 rendered larger, ScaleNative at the app's
	// own) and waits for its answer, or for the freeze's end (final).
	Step(ctx context.Context, held *ClockDoc, n, scale int) (got, final *ClockDoc, err *ClockFault)
	// Render has the held moment rendered once more, so that a sharp picture somebody asks the display host for meanwhile is taken of it.
	Render(ctx context.Context, held *ClockDoc) *ClockFault
	// Resume asks the freeze held to give the clock back and waits for its answer, or for the freeze's end (final).
	Resume(ctx context.Context, held *ClockDoc) (final *ClockDoc, err *ClockFault)
	// Ended waits for the freeze id's own final word (the clock given back), up to wait.
	Ended(ctx context.Context, id string, wait time.Duration) (*ClockDoc, *ClockFault)
	// StepsLog is the name the freeze's step log is reported under, and MissingRows the frames first..last it has no row for.
	StepsLog(id string) string
	MissingRows(id string, first, last int) []int
	// PNG is frame k of the freeze: nil unless a regular file of bounded size with the PNG magic. FramePath is where the caller is told
	// it is kept.
	PNG(id string, k int) []byte
	FramePath(id string, k int) string
	// Close ends the hold on the device's folders.
	Close()
}

// Waiter is the time a clock's waits run on: Now carries a monotonic reading; Wait returns after d or when ctx ends.
type Waiter struct {
	Now  func() time.Time
	Wait func(ctx context.Context, d time.Duration) error
}

// ClockOpener opens the clock control of a device, its waits on w, or says why it cannot be read (a *ReadError).
type ClockOpener func(ctx context.Context, device model.DeviceID, w Waiter) (ClockControl, error)
