package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/motion"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// motion serves `frostline motion`: start and stop the app's per-frame layer export, and read an export (list, timeline, analyze,
// stutter). The readers' folder is the tar of the caller's own snapshot; with none they read the caller's last stop, or the live
// export in the device's frames folder.

const (
	motionTextWait   = 15 * time.Second
	motionLastFolder = "motion-last"
	motionNext       = "frostline motion start, then the interaction, then frostline motion stop DIR"
)

func motionRoot() []string {
	return []string{"motion.jsonl", "tree-start.json", "tree-stop.json", "motion-window.json", "frostline-motion.jsonl", "frostline-motion.1.jsonl"}
}

func isMotionName(name string) bool {
	for _, root := range []string{"", "motion/"} {
		for _, leaf := range motionRoot() {
			if name == root+leaf {
				return true
			}
		}
	}
	return false
}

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
	case "status":
		reply, failed = v.motionStatus(ctx, m)
	case "stop":
		reply, failed, out = v.motionStop(ctx, m, args)
	default:
		reply, failed = v.motionRead(ctx, m, args, action)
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
		return nil, fail("device-failed", "motion start: the observer answered "+status).With("next", encode("frostline motion status"))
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

// motionRead answers list, timeline, analyze and stutter from an export.
func (v *Verbs) motionRead(ctx context.Context, m *mediaCall, a *schema.MotionArgs, action string) (*object, *service.Failure) {
	src, f := v.motionSource(ctx, m, a)
	if f != nil || src == nil {
		return nil, orNoSession(f)
	}
	defer src.close()
	if err := m.c.Commit(); err != nil {
		return nil, fail("permission", "motion authorization changed")
	}
	mo, window, dir := src.mo, src.window, src.dir
	switch action {
	case "list":
		return newObject().set("ok", true).set("dir", dir).set("frames", len(mo.Frames)).set("span_s", py(mo.SpanS(window))).
			set("moved", mo.Moved(int(intOr(a.Top, 15)))).set("layers", len(mo.Layers)), nil
	case "stutter":
		var id int64
		element := deref(a.Element)
		if element != "" {
			var err error
			if id, err = mo.Resolve(element); err != nil {
				return nil, motionFailure(err)
			}
		}
		period := 0.0
		if a.TargetFps != nil && *a.TargetFps != 0 {
			period = 1 / *a.TargetFps
		}
		out, err := mo.Stutter(id, element != "", period)
		if err != nil {
			return nil, motionFailure(err)
		}
		reply := newObject()
		for _, key := range out.Keys() {
			reply.set(key, out.Raw(key))
		}
		return reply.set("ok", true).set("dir", dir).set("hitch_count", out.Count("hitches")), nil
	}
	id, err := mo.Resolve(deref(a.Element))
	if err != nil {
		return nil, motionFailure(err)
	}
	switch action {
	case "timeline":
		rows := mo.Timeline(id, int(max(1, intOr(a.Every, 1))))
		if fields := deref(a.Fields); fields != "" {
			keep := map[string]bool{}
			for _, k := range strings.Split(fields, ",") {
				keep[k] = true
			}
			for i, row := range rows {
				kept := motion.NewObject()
				for _, key := range row.Keys() {
					if keep[key] || key == "t" {
						kept.SetRaw(key, row.Raw(key))
					}
				}
				rows[i] = kept
			}
		}
		return newObject().set("ok", true).set("dir", dir).set("element", mo.Describe(id)).set("time_base", "s from motion start (app clock)").
			set("samples", len(rows)).set("timeline", rows), nil
	case "analyze":
		var channels []string
		if ch := deref(a.Channel); ch != "" {
			channels = strings.Split(ch, ",")
		}
		moves, err := mo.Analyze(id, channels)
		if err != nil {
			return nil, motionFailure(err)
		}
		reply := newObject().set("ok", true).set("dir", dir).set("element", mo.Describe(id)).set("moves", moves)
		if len(moves) == 0 {
			reply.set("note", "this element did not move in the export").set("next", "frostline motion list "+dir)
		}
		if plot := deref(a.Plot); plot != "" && len(moves) > 0 {
			png, err := mo.Plot(id, motion.PlotPick(moves))
			if err != nil {
				return nil, motionFailure(err)
			}
			if f := m.sendBytes("plot", png); f != nil {
				return nil, f
			}
			reply.set("plot", plot)
		}
		return reply, nil
	}
	return nil, fail("usage", "motion "+action+" is not an action").With("next", encode("frostline motion --help"))
}

func motionFailure(err error) *service.Failure {
	var bad *motion.Error
	var none *motion.ErrNoExport
	switch {
	case errors.As(err, &none):
		return fail("usage", err.Error())
	case errors.As(err, &bad):
		return fail("usage", err.Error()).With("next", encode("frostline motion list   (what moved, and the ids to name)"))
	}
	return fail("device-failed", err.Error())
}

// sendBytes gives the caller a file under the argument's name.
func (m *mediaCall) sendBytes(name string, body []byte) *service.Failure {
	if m.c.Artifact == nil {
		return fail("device-failed", "this call cannot deliver a file")
	}
	file, err := os.CreateTemp("", "frostline-media-*")
	if err != nil {
		return fail("device-failed", "could not make the file")
	}
	_ = os.Remove(file.Name())
	defer func() { _ = file.Close() }()
	if _, err := file.Write(body); err != nil {
		return fail("device-failed", "could not make the file")
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		return fail("device-failed", "could not make the file")
	}
	if err := m.c.Artifact(wire.Artifact{Name: wire.SlotName(name), Kind: wire.ArtifactFile, Size: int64(len(body)), Mode: 0o644}, file); err != nil {
		return fail("device-failed", "could not deliver the file")
	}
	return nil
}

// motionNative is the motion verb: one handler serves the action its first argument names. The readers read; start, stop and
// status drive the app's own observer on the caller's device. Motion is a drive verb in the box's rules (frostline_users: not a
// read), so every form needs the owner's grant and declares a repeat that converges: a second start restarts the export, a second
// stop finds none and says so, the readers change nothing.
func (v *Verbs) motionNative() service.Native {
	return service.Native{Name: "motion", Handle: v.serveMotion, Usage: motionUsage, Repeat: service.Converges, Gate: service.GrantRequired, Read: service.ReadRefused, OnLiveDevice: true}
}

func (v *Verbs) frameNative() service.Native {
	// frame acts on the device the caller has up, as motion, take and record do (a code-mode run resolves its own device only so).
	return service.Native{Name: "frame", Handle: v.serveFrame, Usage: frameUsage, Repeat: service.Converges, Gate: service.GrantRequired, Read: service.ReadRefused, Concurrent: true, OnLiveDevice: true,
		NothingRunning: v.frameNothingRunning, NothingRunningNamed: true}
}

// frameNothingRunning is a member's frame call on a device nobody ever started: there is no session to freeze.
func (v *Verbs) frameNothingRunning(c *service.Request) service.Reply {
	if c.Stderr == nil {
		c.Stderr = c.Stdout // the answer is captured from stdout alone
	}
	return v.begin(c, "frame").failed(fail("no-session", "frame needs a running device (no session)").With("next", encode("frostline up APP")))
}
