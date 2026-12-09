package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"time"

	"frostline/service"
)

// The app's per-frame layer export is a take's (`frostline record DIR --layers`, the record worker starts and stops it); this
// core only asks the observer what it holds, for status (`capture`).

const motionTextWait = 15 * time.Second

func intOr(n *int64, fallback int64) int64 {
	if n == nil {
		return fallback
	}
	return *n
}

// motionStatus asks the live device's observer whether a motion capture is running and what it holds.
func (v *Verbs) motionStatus(ctx context.Context, m *mediaCall) (*object, *service.Failure) {
	if _, f := m.live(ctx); f != nil {
		return nil, f
	}
	dev, f := v.mediaDevice(ctx, m)
	if f != nil || dev == nil {
		return nil, f
	}
	defer dev.Close()
	m.r.scale = dev.TimeScale()
	raw, err := dev.Command(ctx, "motion", "status", motionTextWait)
	if err != nil {
		return nil, readFailure(err)
	}
	var fields map[string]json.RawMessage
	_ = json.Unmarshal(raw, &fields)
	reply := newObject()
	for _, key := range orderedKeys(raw) {
		switch key {
		case "n", "verb", "queued_ms", "run_ms":
		default:
			reply.set(key, fields[key])
		}
	}
	var status string
	_ = json.Unmarshal(fields["status"], &status)
	return reply.set("ok", status == "ok"), nil
}

// CaptureState is the motion capture state of the caller's live device as status reports it (`capture`): what `motion status` told,
// without the verdict fields every reply has. nil when the device is not up or its observer cannot say.
func (v *Verbs) CaptureState(ctx context.Context, c *service.Request) json.RawMessage {
	reply, f := v.motionStatus(ctx, v.mediaBegin(c, "status"))
	if f != nil || reply == nil {
		return nil
	}
	reply.drop("ok")
	body, err := json.Marshal(reply)
	if err != nil {
		return nil
	}
	return body
}

// orderedKeys are an object's keys in the order its text gives them.
func orderedKeys(raw []byte) []string {
	dec := json.NewDecoder(bytes.NewReader(raw))
	if token, err := dec.Token(); err != nil || token != json.Delim('{') {
		return nil
	}
	var keys []string
	for dec.More() {
		token, err := dec.Token()
		if err != nil {
			break
		}
		keys = append(keys, fmt.Sprint(token))
		var skip json.RawMessage
		if dec.Decode(&skip) != nil {
			break
		}
	}
	return keys
}

func (v *Verbs) frameNative() service.Native {
	// frame acts on the device the caller has up, as record does (a code-mode run resolves its own device only so).
	return service.Native{Name: "frame", Handle: v.serveFrame, Usage: frameUsage, Repeat: service.Converges, Concurrent: true}
}
