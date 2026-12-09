package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// motion serves `frostline motion`: start and stop the app's per-frame layer export. `frostline record analyze DIR` reads the
// folder stop writes, on the caller's machine (cli/recordanalyze).

const (
	motionTextWait = 15 * time.Second
	motionNext     = "frostline motion start, then the interaction, then frostline motion stop DIR"
)

func (v *Verbs) serveMotion(ctx context.Context, c *service.Request) (service.Reply, error) {
	m := v.mediaBegin(c, "motion")
	args, ok := service.TypedArguments(c.Args).(*schema.MotionArgs)
	if !ok {
		return m.r.failed(fail("usage", "invalid motion arguments")), nil
	}
	action := deref(args.Action)
	var reply *object
	var failed *service.Failure
	var out *service.Reply
	switch action {
	case "start":
		reply, failed = v.motionStart(ctx, m, args)
	case "stop":
		reply, failed, out = v.motionStop(ctx, m, args)
	default:
		failed = fail("usage", "motion "+action+" is not an action").With("next", encode("frostline motion --help"))
	}
	if out != nil {
		return *out, nil
	}
	if failed != nil {
		return m.r.failed(failed), nil
	}
	return m.r.finish(reply), nil
}

// motionStartUsage is what `motion start` refuses of its own arguments, whether or not the device has an app.
func motionStartUsage(a *schema.MotionArgs) *service.Failure {
	if mb := intOr(a.Mb, 64); mb < 1 || mb > 1024 {
		return fail("usage", "--mb must be between 1 and 1024").With("next", encode("frostline motion start --mb 64"))
	}
	return nil
}

// motionUsage is the check the server runs before any gate (service.Native.Usage).
func motionUsage(a service.Args) *service.Failure {
	args, ok := service.TypedArguments(a).(*schema.MotionArgs)
	if !ok || deref(args.Action) != "start" {
		return nil
	}
	return motionStartUsage(args)
}

func intOr(n *int64, fallback int64) int64 {
	if n == nil {
		return fallback
	}
	return *n
}

func (v *Verbs) motionStart(ctx context.Context, m *mediaCall, a *schema.MotionArgs) (*object, *service.Failure) {
	rec, f := m.live(ctx)
	if f != nil || rec == nil {
		return nil, orNoSession(f)
	}
	dev, f := v.mediaDevice(ctx, m)
	if f != nil || dev == nil {
		return nil, orNoSession(f)
	}
	defer dev.Close()
	m.r.scale = dev.TimeScale()
	if f := motionStartUsage(a); f != nil {
		return nil, f
	}
	argument := fmt.Sprintf("start layers=%d frames=%d bytes=%d", intOr(a.Layers, 2000), intOr(a.Frames, 36000), intOr(a.Mb, 64)<<20)
	raw, err := dev.Command(ctx, "motion", argument, motionTextWait)
	if err != nil {
		return nil, readFailure(err)
	}
	var r map[string]json.RawMessage
	_ = json.Unmarshal(raw, &r)
	var status string
	hasStatus := json.Unmarshal(r["status"], &status) == nil
	var verb string
	_ = json.Unmarshal(r["verb"], &verb)
	if status != "ok" {
		_, hasOn := r["on"]
		if !hasStatus || strings.Contains(status, "unknown") || verb != "motion" || !hasOn {
			return nil, fail("unsupported", fmt.Sprintf("this kit's observer has no motion export (status %s)", observe.PyRepr(status))).With("next", encode("frostline update   (motion needs canon 4.36 or later)"))
		}
		return nil, fail("device-failed", "motion start: the observer answered "+status).With("next", encode("frostline status"))
	}
	var tree any
	if nodes, nerr := dev.Nodes(ctx); nerr == nil {
		tree = treeDoc(nodes)
	}
	live := liveRecord{Started: float64(time.Now().UnixNano()) / 1e9}
	if tree != nil {
		live.Tree, _ = json.Marshal(tree)
	}
	v.setLive(rec.ID, live)
	return newObject().set("ok", true).set("on", true).set("t_start", jsonAny(r["t_start"])).set("time_scale", dev.TimeScale()).
		set("next", "do the interaction, then: frostline motion stop /tmp/motion"), nil
}

func jsonAny(raw json.RawMessage) any {
	if len(raw) == 0 {
		return nil
	}
	return raw
}

// treeDoc is the screen's nodes as the export keeps them beside it: the labels the readers match an element by.
func treeDoc(nodes []ports.MediaNode) map[string]any {
	list := make([]map[string]any, 0, len(nodes))
	for _, n := range nodes {
		node := map[string]any{"f": n.Frame}
		for key, value := range map[string]string{"label": n.Label, "text": n.Text, "id": n.ID} {
			if value != "" {
				node[key] = value
			}
		}
		list = append(list, node)
	}
	return map[string]any{"nodes": list}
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

// motionNative is the motion verb: one handler serves the action its first argument names. The readers read; start, stop and
// status drive the app's own observer on the caller's device. Motion is a drive verb in the box's rules (frostline_users: not a
// read), so every form needs the owner's grant and declares a repeat that converges: a second start restarts the export, a second
// stop finds none and says so, the readers change nothing.
func (v *Verbs) motionNative() service.Native {
	return service.Native{Name: "motion", Handle: v.serveMotion, Usage: motionUsage, Repeat: service.Converges}
}

func (v *Verbs) frameNative() service.Native {
	// frame acts on the device the caller has up, as motion, take and record do (a code-mode run resolves its own device only so).
	return service.Native{Name: "frame", Handle: v.serveFrame, Usage: frameUsage, Repeat: service.Converges, Concurrent: true}
}
