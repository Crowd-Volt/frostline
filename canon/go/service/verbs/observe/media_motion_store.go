package observeverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"sort"
	"time"

	"frostline/api/wire"
	"frostline/domain/motion"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// liveRecord is what `motion start` kept of its session for `motion stop`: when it began and the screen's labels then. It is the
// core's own memory: a core that restarted between the two stops with neither (the export is still whole).
type liveRecord struct {
	Tree    json.RawMessage
	Started float64
}

// callerKey names whose last stop it is: the account's uid and, for a call made for a member through the service's own front, the member.
func callerKey(c *service.Request) string {
	return fmt.Sprintf("%d/%s", c.Principal.UID, c.Principal.Account)
}

// lastStop is a caller's latest export, which the readers that name no folder read.
type lastStop struct {
	files  tarFiles
	where  string
	device string // the device it was stopped on: a reader on another device does not read it
}

func (v *Verbs) setLive(id string, live liveRecord) {
	v.mediaMu.Lock()
	defer v.mediaMu.Unlock()
	if v.live == nil {
		v.live = map[string]liveRecord{}
	}
	v.live[id] = live
}

func (v *Verbs) takeLive(id string) liveRecord {
	v.mediaMu.Lock()
	defer v.mediaMu.Unlock()
	live := v.live[id]
	delete(v.live, id)
	return live
}

// keepLast makes an export the caller's last stop; the one it replaces is closed.
func (v *Verbs) keepLast(key string, last *lastStop) {
	v.mediaMu.Lock()
	defer v.mediaMu.Unlock()
	if v.last == nil {
		v.last = map[string]*lastStop{}
	}
	if old := v.last[key]; old != nil {
		old.files.close()
	}
	v.last[key] = last
}

// motionReadLimit is the most of an export a reader loads: what --max-mb allows a stop by default.
const motionReadLimit = 512 << 20

// motionData is the export a reader reads, with the folder its answer names and where the data must be closed.
type motionData struct {
	mo     *motion.Export
	owned  tarFiles
	dir    string
	logs   []ports.LogFile
	window float64
}

func (d *motionData) close() {
	d.owned.close()
	for _, f := range d.logs {
		_ = f.Close()
	}
}

func section(f *os.File) io.Reader {
	info, err := f.Stat()
	if err != nil {
		return bytes.NewReader(nil)
	}
	return io.NewSectionReader(f, 0, info.Size())
}

// sourceOf is the export in a set of files (the keys the stop wrote, under a folder prefix): motion.jsonl, else the ring's segments.
func sourceOf(files tarFiles, prefix string) *motion.Source {
	src := &motion.Source{}
	if f := files[prefix+"motion.jsonl"]; f != nil {
		src.Files = append(src.Files, section(f))
	} else {
		for _, name := range []string{"frostline-motion.1.jsonl", "frostline-motion.jsonl"} {
			if f := files[prefix+name]; f != nil {
				src.Files = append(src.Files, section(f))
			}
		}
	}
	src.TreeStart, src.TreeStop = slurp(files[prefix+"tree-start.json"]), slurp(files[prefix+"tree-stop.json"])
	return src
}

// motionSource finds the export a reader reads: the caller's folder, else their last stop, else the live export.
func (v *Verbs) motionSource(ctx context.Context, m *mediaCall, a *schema.MotionArgs) (*motionData, *service.Failure) {
	given := deref(a.Dir)
	hint := "frostline motion start ... frostline motion stop /tmp/motion"
	load := func(src *motion.Source, where string) (*motion.Export, *service.Failure) {
		mo, err := motion.Load(src, where)
		if err != nil {
			return nil, fail("usage", err.Error()).With("next", encode(hint))
		}
		return mo, nil
	}
	if m.c.InputFile != nil {
		files, err := readTar(m.c.InputFile, isMotionName, motionReadLimit)
		if err != nil {
			return nil, fail("usage", "could not read the folder: "+err.Error())
		}
		prefix, dir := "", given
		if files["motion.jsonl"] == nil && files["motion/motion.jsonl"] != nil {
			prefix, dir = "motion/", given+"/motion" // a recording's motion folder (record --motion, --slowmo)
		}
		mo, f := load(sourceOf(files, prefix), dir)
		if f != nil {
			files.close()
			return nil, f
		}
		return &motionData{mo: mo, dir: dir, window: windowOf(slurp(files[prefix+"motion-window.json"])), owned: files}, nil
	}
	if _, _, f := m.session(ctx); f != nil { // the read gate first: nothing is read for a caller who may not read this device
		return nil, f
	}
	v.mediaMu.Lock()
	last := v.last[callerKey(m.c)]
	v.mediaMu.Unlock()
	if last != nil && last.device == m.logs.device {
		mo, f := load(sourceOf(last.files, ""), last.where)
		if f != nil {
			return nil, f
		}
		return &motionData{mo: mo, dir: last.where, window: windowOf(slurp(last.files["motion-window.json"]))}, nil
	}
	rec, _, f := m.session(ctx)
	if f != nil {
		return nil, f
	}
	if rec != nil && !rec.Frames.IsZero() {
		data := &motionData{}
		src := &motion.Source{}
		for _, name := range []string{"frostline-motion.1.jsonl", "frostline-motion.jsonl"} {
			file, err := v.Logs.Open(ctx, rec.Frames, name)
			if err != nil {
				continue
			}
			data.logs = append(data.logs, file)
			src.Files = append(src.Files, io.NewSectionReader(file, 0, file.Size()))
		}
		if len(src.Files) > 0 {
			dir := v.Logs.Where(rec.Frames, "")
			mo, f := load(src, dir)
			if f != nil {
				data.close()
				return nil, f
			}
			data.mo, data.dir = mo, dir
			return data, nil
		}
	}
	return nil, fail("usage", "no motion export: name its directory").With("next", encode(hint))
}

func windowOf(raw []byte) float64 {
	var doc struct {
		Window *float64 `json:"window_s"`
	}
	if json.Unmarshal(raw, &doc) == nil && doc.Window != nil {
		return *doc.Window
	}
	return 0
}

func slurp(f *os.File) []byte {
	if f == nil {
		return nil
	}
	body, _ := io.ReadAll(io.LimitReader(section(f), 8<<20))
	return body
}

// temp is an unlinked private file holding body.
func temp(body []byte) (*os.File, error) {
	file, err := os.CreateTemp("", "frostline-media-*")
	if err != nil {
		return nil, fmt.Errorf("make a private file: %w", err)
	}
	_ = os.Remove(file.Name())
	if _, err := file.Write(body); err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("fill a private file: %w", err)
	}
	return file, nil
}

// maxBytes is --max-mb in bytes.
func maxBytes(mb *int64) (float64, *service.Failure) {
	limit := float64(intOr(mb, 512)) * 1e6
	if math.IsNaN(limit) || math.IsInf(limit, 0) || limit <= 0 {
		return 0, fail("usage", "--max-mb must be finite and positive").With("next", encode(motionNext))
	}
	return limit, nil
}

// motionStop ends the export: the observer stops, the ring's segments are merged into one file under --max-mb, the screen's labels
// at the start and the stop are kept beside it, and the folder goes to the caller as the call's artifact. The last stop is kept for
// the readers that name no folder.
func (v *Verbs) motionStop(ctx context.Context, m *mediaCall, a *schema.MotionArgs) (*object, *service.Failure, *service.Reply) {
	rec, f := m.live(ctx)
	if f != nil || rec == nil {
		return nil, orNoSession(f), nil
	}
	where := deref(a.Dir)
	if where == "" {
		return nil, fail("usage", "motion stop DIR: where to write the export").With("next", encode("frostline motion stop /tmp/motion")), nil
	}
	dev, f := v.mediaDevice(ctx, m)
	if f != nil || dev == nil {
		return nil, orNoSession(f), nil
	}
	defer dev.Close()
	scale := dev.TimeScale()
	m.r.scale = scale
	raw, err := dev.Command(ctx, "motion", "stop", motionTextWait)
	if err != nil {
		return nil, readFailure(err), nil
	}
	limit, f := maxBytes(a.MaxMb)
	if f != nil {
		return nil, f, nil
	}
	export := tarFiles{}
	keep := false
	defer func() {
		if !keep {
			export.close()
		}
	}()
	jsonl, f := v.collectMotion(ctx, rec, limit, intOr(a.MaxMb, 512))
	if f != nil {
		return nil, f, nil
	}
	export["motion.jsonl"] = jsonl
	started := v.takeLive(rec.ID)
	put := func(name string, body []byte) {
		if file, perr := temp(body); perr == nil {
			export[name] = file
		}
	}
	if len(started.Tree) > 0 && string(started.Tree) != "null" {
		put("tree-start.json", started.Tree)
	}
	var stopTree []byte
	if nodes, nerr := dev.Nodes(ctx); nerr == nil {
		stopTree, _ = json.Marshal(treeDoc(nodes))
		put("tree-stop.json", stopTree)
	}
	windowS := math.NaN()
	if started.Started > 0 {
		windowS = observe.Round((float64(time.Now().UnixNano())/1e9-started.Started)/float64(max(1, scale)), 4)
		window, _ := json.Marshal(map[string]observe.PyFloat{"window_s": observe.PyFloat(windowS)})
		window = bytes.Replace(window, []byte("}"), []byte(`,"basis":"motion start to stop, app seconds"}`), 1)
		put("motion-window.json", window)
	}
	mo, lerr := motion.Load(sourceOf(export, ""), where)
	if lerr != nil {
		return nil, fail("usage", lerr.Error()).With("next", encode(motionNext)), nil
	}
	// the export is whole: the ring goes, and a load that failed leaves it
	for _, name := range []string{"frostline-motion.1.jsonl", "frostline-motion.jsonl"} {
		_ = dev.Remove(ctx, name) // the export lives on the prefix's tmpfs: do not leave megabytes behind
	}
	span := 0.0
	if !math.IsNaN(windowS) {
		span = windowS
	}
	summary := newObject()
	var observed map[string]json.RawMessage
	_ = json.Unmarshal(raw, &observed)
	for _, key := range []string{"frames", "bytes", "segments", "layers", "walked_per_frame", "changes", "walk_us_mean", "walk_us_max", "truncated_layers", "stop_reason"} {
		value, have := observed[key]
		if !have {
			value = json.RawMessage("null")
		}
		summary.set(key, value)
	}
	timeBase := "device"
	if scale > 1 {
		timeBase = "app"
	}
	summary.set("ok", true).set("out", where).set("frames_kept", len(mo.Frames)).set("span_s", py(mo.SpanS(span))).
		set("window_s", windowOrNull(windowS)).set("time_base", timeBase).set("time_scale", scale)
	moved := mo.Moved(12)
	summary.set("moved", moved)
	if len(moved) > 0 {
		element := fmt.Sprint(moved[0].Int("id"))
		if label := moved[0].String("label"); label != "" {
			element = quotedJSON(label)
		}
		summary.set("next", fmt.Sprintf("frostline motion analyze %s --element %s", where, element))
	}
	if body, merr := json.MarshalIndent(summary, "", " "); merr == nil {
		put("summary.json", body)
	}
	if out := m.sendFolder(export); out != nil {
		return nil, nil, out
	}
	keep = true
	v.keepLast(callerKey(m.c), &lastStop{files: export, where: where, device: m.logs.device})
	return summary, nil, nil
}

func windowOrNull(w float64) any {
	if math.IsNaN(w) {
		return nil
	}
	return observe.PyFloat(w)
}

func quotedJSON(s string) string {
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(s)
	return string(bytes.TrimRight(out.Bytes(), "\n"))
}

// collectMotion merges the ring's segments (older first) into one private file, under the byte limit.
func (v *Verbs) collectMotion(ctx context.Context, rec *record, limit float64, mb int64) (*os.File, *service.Failure) {
	var files []ports.LogFile
	defer func() {
		for _, f := range files {
			_ = f.Close()
		}
	}()
	var total int64
	for _, name := range []string{"frostline-motion.1.jsonl", "frostline-motion.jsonl"} {
		file, err := v.Logs.Open(ctx, rec.Frames, name)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, fail("permission", "could not safely open the motion export")
		}
		files = append(files, file)
		total += file.Size()
	}
	if float64(total) > limit {
		return nil, fail("usage", fmt.Sprintf("the export is %.0f MB, over --max-mb %d", float64(total)/1e6, mb)).With("next", encode(motionNext))
	}
	target, err := temp(nil)
	if err != nil {
		return nil, fail("device-failed", "could not write the motion export")
	}
	for _, file := range files {
		if _, err := io.Copy(target, io.NewSectionReader(file, 0, file.Size())); err != nil {
			_ = target.Close()
			return nil, fail("device-failed", "could not copy the motion export")
		}
	}
	return target, nil
}

// sendFolder gives the caller the files as a folder, under the argument's name. A nil result means it was sent.
func (m *mediaCall) sendFolder(files tarFiles) *service.Reply { return m.sendTar("dir", files) }

// sendTar gives the caller the files as the folder the named slot takes.
func (m *mediaCall) sendTar(slot wire.SlotName, files tarFiles) *service.Reply {
	failed := func(text string) *service.Reply {
		reply := service.FailCode(wire.CodeDeviceFailure, text).Outcome()
		return &reply
	}
	if m.c.Artifact == nil {
		return failed("this call cannot deliver a folder")
	}
	archive, err := temp(nil)
	if err != nil {
		return failed("could not make the export's archive")
	}
	defer func() { _ = archive.Close() }()
	writer := tar.NewWriter(archive)
	names := make([]string, 0, len(files))
	for name := range files {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		info, ierr := files[name].Stat()
		if ierr != nil {
			return failed("could not read the export")
		}
		if writer.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: info.Size(), Typeflag: tar.TypeReg, ModTime: time.Now()}) != nil {
			return failed("could not archive the export")
		}
		if _, cerr := io.Copy(writer, io.NewSectionReader(files[name], 0, info.Size())); cerr != nil {
			return failed("could not archive the export")
		}
	}
	if writer.Close() != nil {
		return failed("could not archive the export")
	}
	size, serr := archive.Seek(0, io.SeekEnd)
	if _, rerr := archive.Seek(0, io.SeekStart); serr != nil || rerr != nil {
		return failed("could not archive the export")
	}
	if err := m.c.Artifact(wire.Artifact{Name: slot, Kind: wire.ArtifactDir, Size: size}, archive); err != nil {
		return failed("could not deliver the export")
	}
	return nil
}
