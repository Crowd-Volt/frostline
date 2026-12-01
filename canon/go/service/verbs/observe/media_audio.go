package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"image/draw"
	"image/png"
	"io"
	"math"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"sort"
	"strconv"
	"strings"

	"frostline/domain/audio"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// audio serves `frostline audio`: the device's audio capture (DisplayHost's audiohald writes frames/audio/device.wav and
// device.json), per-window levels, a standalone WAV copy, or an MP4 with the audio placed at its device time against a take's
// frames (--mux TAKE).

const mixSilenceDBFS = -60.0

func (v *Verbs) serveAudio(ctx context.Context, c *service.Request) (service.Reply, error) {
	m := v.mediaBegin(c, "audio")
	args, ok := service.TypedArguments(c.Args).(*schema.AudioArgs)
	if !ok {
		return m.r.failed(fail("usage", "invalid audio arguments")), nil
	}
	reply, failed := v.audio(ctx, m, args)
	if failed != nil {
		return m.r.failed(failed), nil
	}
	return m.r.finish(reply), nil
}

// capture is where a session's audio is: the folder, and whether it is the live device's.
type capture struct {
	dir  model.GuestPath
	live bool
}

func audioDirs(rec *record) (live, run model.GuestPath) {
	return rec.Frames.Join("audio"), model.NewGuestPath(rec.Run).Join("audio")
}

// find is frostline_audio.find: the live device's capture, else the copy `down` left in the run.
func (v *Verbs) findAudio(ctx context.Context, rec *record) (capture, bool) {
	live, run := audioDirs(rec)
	for _, c := range []capture{{live, true}, {run, false}} {
		if c.dir.IsZero() {
			continue
		}
		if file, err := v.Logs.Open(ctx, c.dir, "device.wav"); err == nil {
			_ = file.Close()
			return c, true
		}
	}
	return capture{}, false
}

// noAudio is frostline_errors.no_audio: which of the three it is.
func (v *Verbs) noAudio(ctx context.Context, rec *record, env string) *service.Failure {
	live, run := audioDirs(rec)
	var dirs []string
	have := false
	for _, d := range []model.GuestPath{live, run} {
		if d.IsZero() {
			continue
		}
		dirs = append(dirs, v.dirName(d))
		if _, err := v.Logs.Entries(ctx, d); err == nil {
			have = true
		}
	}
	switch {
	case env == "0":
		return fail("not-found", "no audio capture in this session: FROSTLINE_AUDIO_CAPTURE=0 is set, which turns the capture off").With("why", encode("capture-off")).With("next", encode("unset FROSTLINE_AUDIO_CAPTURE; frostline down; frostline up NAME"))
	case have:
		return fail("not-found", "no audio capture in this session yet: the device's audio server is on, but the app has not played a sound").With("why", encode("nothing-played")).With("next", encode("make the app play something (tap what starts it), then: frostline audio"))
	}
	where := "audio folder"
	if len(dirs) > 0 {
		where = dirs[0]
	}
	return fail("not-found", fmt.Sprintf("no audio capture in this session: the device's audio server did not start one (no %s). The session was started "+
		"without audio, or with FROSTLINE_AUDIO_CAPTURE=0", where)).With("why", encode("audio-server-off")).With("next", encode("frostline down; frostline up NAME   (without FROSTLINE_AUDIO_CAPTURE=0), then play a sound and run frostline audio"))
}

// The bounds of a capture verb's work: the windows of a stats pass, a take's frame list, its frame size and its video bytes.
const (
	maxWindows     = 100000
	maxFramesJSON  = 32 << 20
	maxFramePixels = 16 << 20
	maxMuxBytes    = 128 << 30
)

func (v *Verbs) audio(ctx context.Context, m *mediaCall, a *schema.AudioArgs) (*object, *service.Failure) {
	window := 1.0
	if a.Window != nil {
		window = *a.Window
	}
	if math.IsNaN(window) || window <= 0 || window > 3600 {
		return nil, fail("usage", "--window must be a number of seconds above 0 and at most 3600").With("next", encode("frostline audio --window 1"))
	}
	fps := int64(60)
	if a.Fps != nil {
		fps = *a.Fps
	}
	if fps < 1 || fps > 240 {
		return nil, fail("usage", "--fps must be between 1 and 240").With("next", encode("frostline audio --mux TAKE --out FILE.mp4 --fps 60"))
	}
	var rec *record
	var ident *takeIdent
	var files tarFiles
	if deref(a.Mux) != "" {
		var f *service.Failure
		if files, ident, rec, f = v.takeSource(ctx, m); f != nil || rec == nil || ident == nil {
			return nil, orNoSession(f)
		}
		defer files.close()
	} else {
		var f *service.Failure
		if rec, _, f = m.session(ctx); f != nil {
			return nil, f
		}
		if rec == nil {
			return nil, fail("no-session", "no frostline session")
		}
	}
	found, ok := v.findAudio(ctx, rec)
	if !ok {
		return nil, v.noAudio(ctx, rec, m.c.Env["FROSTLINE_AUDIO_CAPTURE"])
	}
	wav, err := v.Logs.Open(ctx, found.dir, "device.wav")
	if err != nil {
		return nil, fail("permission", "could not safely open the audio capture")
	}
	defer func() { _ = wav.Close() }()
	meta := v.audioMeta(ctx, found.dir)
	label := "live"
	if !found.live {
		label = "run copy (after down)"
	}
	out := newObject().set("ok", true).set("dir", v.dirName(found.dir)).set("session", nilIfEmpty(rec.ID)).set("capture", label)
	if cerr := m.c.Commit(); cerr != nil {
		return nil, denial(&authz.Denial{Message: "authorization changed"})
	}
	switch {
	case deref(a.Mux) != "":
		if deref(a.Out) == "" {
			return nil, fail("usage", "--mux needs --out FILE.mp4 (or .mkv)")
		}
		if ident == nil {
			return nil, fail("permission", "The recording has no verifiable source session.")
		}
		if f := v.muxAudio(ctx, m, a, out, files, ident, wav, meta, fps); f != nil {
			return nil, f
		}
	case deref(a.Out) != "":
		n, rate := meta.Frames(wav.Size())
		if f := m.sendWAV(wav, n, rate); f != nil {
			return nil, f
		}
		out.set("copy", newObject().set("path", deref(a.Out)).set("frames", n).set("seconds", py(observe.Round(float64(n)/float64(rate), 3))))
	}
	if n, rate := meta.Frames(wav.Size()); n > 0 && float64(n)/math.Max(1, math.Floor(float64(rate)*window)) > maxWindows {
		return nil, fail("usage", fmt.Sprintf("--window %g gives more than %d windows for this capture: use a longer window", window, maxWindows)).With("next", encode("frostline audio --window 1"))
	}
	st, err := audio.Measure(wav, wav.Size(), meta, window, mixSilenceDBFS, v.dirName(found.dir)+"/device.wav")
	if err != nil {
		return nil, fail("device-failed", err.Error())
	}
	out.set("stats", statsObject(st, window, flag(a.PerWindow)))
	return out, nil
}

// dirName is the recorded path of a folder, for the answer.
func (v *Verbs) dirName(dir model.GuestPath) string { return path.Dir(v.Logs.Where(dir, "x")) }

func (v *Verbs) audioMeta(ctx context.Context, dir model.GuestPath) audio.Meta {
	file, err := v.Logs.Open(ctx, dir, "device.json")
	if err != nil {
		return audio.ParseMeta(nil)
	}
	defer func() { _ = file.Close() }()
	body, err := io.ReadAll(io.NewSectionReader(file, 0, min(file.Size(), 1<<20)))
	if err != nil {
		return audio.ParseMeta(nil)
	}
	return audio.ParseMeta(body)
}

func statsObject(st *audio.Stats, window float64, perWindow bool) *object {
	seconds := observe.Round(float64(st.Frames)/float64(st.Rate), 3)
	o := newObject().set("path", st.Path).set("seconds", py(seconds)).set("rate", st.Rate).set("frames", st.Frames).
		set("non_silent_windows", st.NonSilent).set("windows", len(st.Rows)).set("window_s", py(window))
	if len(st.Rows) == 0 {
		o.set("rms_max", 0).set("peak_max", 0)
	} else {
		o.set("rms_max", py(st.RMSMax)).set("peak_max", py(st.PeakMax))
	}
	for _, key := range []string{"underruns", "underrun_frames", "dropped_late_frames", "clipped_samples", "io_sessions", "epoch"} {
		o.set(key, st.Meta.Get(key))
	}
	if perWindow {
		rows := make([]*object, 0, len(st.Rows))
		for _, r := range st.Rows {
			row := newObject()
			if r.First {
				row.set("t", 0)
			} else {
				row.set("t", py(observe.Round(r.T, 3)))
			}
			row.set("rms", py(r.RMS)).set("peak", py(r.Peak))
			if r.RMSDBFS != nil {
				row.set("rms_dbfs", py(*r.RMSDBFS))
			} else {
				row.set("rms_dbfs", nil)
			}
			rows = append(rows, row)
		}
		o.set("per_window", rows)
	}
	return o
}

// sendWAV gives the caller a standalone WAV of the capture, its header written for the bytes on disk.
func (m *mediaCall) sendWAV(wav ports.LogFile, n, rate int64) *service.Failure {
	file, err := os.CreateTemp("", "frostline-audio-*")
	if err != nil {
		return fail("device-failed", "could not make the copy")
	}
	_ = os.Remove(file.Name())
	defer func() { _ = file.Close() }()
	if _, err := file.Write(audio.WAVHeader(n, rate)); err != nil {
		return fail("device-failed", "could not make the copy")
	}
	if _, err := io.Copy(file, io.NewSectionReader(wav, audio.Header, n*4)); err != nil {
		return fail("device-failed", "could not make the copy")
	}
	return m.sendFile("out", file)
}

// takeIdent is the take's session.json: which session it was recorded from.
type takeIdent struct {
	Session  string  `json:"session"`
	Recorded string  `json:"run"`
	Epoch    float64 `json:"audio_epoch_monotonic_ns"`
}

// takeSource is _take_source: a take names the session it was recorded from. Only a trusted run record provides source paths on a
// team box; on a single-user box the take's own record names them.
func (v *Verbs) takeSource(ctx context.Context, m *mediaCall) (tarFiles, *takeIdent, *record, *service.Failure) {
	if m.c.InputFile == nil {
		return nil, nil, nil, fail("permission", "The recording has no verifiable source session.")
	}
	files, err := readTar(m.c.InputFile, func(name string) bool {
		return name == "session.json" || name == "frames.json" || name == "frames.raw" || strings.HasPrefix(name, "frames/") && strings.HasSuffix(name, ".png")
	}, mediaLimit)
	if err != nil {
		return nil, nil, nil, fail("usage", "could not read the folder: "+err.Error())
	}
	file := files["session.json"]
	if file == nil {
		files.close()
		return nil, nil, nil, fail("permission", "The recording has no verifiable source session.")
	}
	var ident takeIdent
	var raw map[string]json.RawMessage
	body, _ := io.ReadAll(io.NewSectionReader(file, 0, 32769))
	if json.Unmarshal(body, &raw) != nil || json.Unmarshal(body, &ident) != nil || ident.Session == "" {
		files.close()
		return nil, nil, nil, fail("permission", "The recording source could not be verified.")
	}
	if !m.logs.who.Team {
		rec := parseRecord(body)
		if rec == nil {
			files.close()
			return nil, nil, nil, fail("permission", "The recording source could not be verified.")
		}
		rec.ID = ident.Session
		return files, &ident, rec, nil
	}
	if ident.Recorded == "" {
		files.close()
		return nil, nil, nil, fail("permission", "The recording source could not be verified.")
	}
	sessions, err := v.Logs.Sessions(ctx)
	if err != nil {
		files.close()
		return nil, nil, nil, fail("device-failed", "the device's session record could not be read; nothing was done")
	}
	keys := make([]string, 0, len(sessions))
	for k := range sessions {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		rec := parseRecord(sessions[k])
		if rec == nil || rec.ID != ident.Session || path.Base(strings.TrimRight(rec.Run, "/")) != path.Base(strings.TrimRight(ident.Recorded, "/")) {
			continue
		}
		if f := m.logs.gate(ctx, rec.Device, rec); f != nil {
			files.close()
			return nil, nil, nil, f
		}
		return files, &ident, rec, nil
	}
	files.close()
	return nil, nil, nil, fail("permission", "The recording source could not be verified.")
}

func (m *mediaCall) sendFile(name string, file *os.File) *service.Failure {
	size, err := file.Seek(0, io.SeekEnd)
	if _, rerr := file.Seek(0, io.SeekStart); err != nil || rerr != nil || m.c.Artifact == nil {
		return fail("device-failed", "could not deliver the file")
	}
	if err := m.c.Artifact(artifactFile(name, size), file); err != nil {
		return fail("device-failed", "could not deliver the file")
	}
	return nil
}

var errNoFFmpeg = errors.New("ffmpeg not found (set FROSTLINE_FFMPEG)")

func ffmpegPath() (string, error) {
	if p := os.Getenv("FROSTLINE_FFMPEG"); p != "" {
		if info, err := os.Stat(p); err == nil && info.Mode()&0o111 != 0 {
			return p, nil
		}
		return "", errNoFFmpeg
	}
	p, err := exec.LookPath("ffmpeg")
	if err != nil {
		return "", errNoFFmpeg
	}
	return p, nil
}

type takeFrames struct {
	T0Mono   *float64        `json:"t0_mono"`
	Rows     json.RawMessage `json:"-"`
	Mono     []float64       `json:"mono"`
	OriginNS float64         `json:"origin_ns"`
	WindowMS float64         `json:"window_ms"`
	W        int             `json:"w"`
	H        int             `json:"h"`
	Width    int             `json:"width"`
	Height   int             `json:"height"`
}

type presentRow struct {
	PresentNS *float64 `json:"present_ns"`
	I         int      `json:"i"`
}

// times are the frames' clock times (s), t0 the take's start, and the rows when the take is a `frostline record` one.
// firstOf is the first of the times, 0 for none.
func firstOf(times []float64) float64 {
	if len(times) == 0 {
		return 0
	}
	return times[0]
}

func (f *takeFrames) times() (times []float64, rows []presentRow, t0 float64) {
	if json.Unmarshal(f.Rows, &rows) == nil && len(rows) > 0 && rows[0].PresentNS != nil {
		for _, r := range rows {
			var ns float64
			if r.PresentNS != nil {
				ns = *r.PresentNS
			}
			times = append(times, ns/1e9)
		}
		return times, rows, firstOf(times)
	}
	rows = nil
	t0 = 0
	if len(f.Mono) > 0 {
		t0 = f.Mono[0]
	}
	if f.T0Mono != nil {
		t0 = *f.T0Mono
	}
	return f.Mono, nil, t0
}

// muxWindow is _mux_window: the audio window against the take, in video seconds.
func muxWindow(f *takeFrames, meta audio.Meta, wavSize int64) (*object, float64, bool) {
	times, _, t0 := f.times()
	if len(times) == 0 {
		return nil, 0, false
	}
	if f.OriginNS != 0 {
		t0 = f.OriginNS / 1e9
	}
	n, rate := meta.Frames(wavSize)
	epoch, _ := meta.Epoch("monotonic_ns")
	a0 := float64(epoch)/1e9 - t0
	a1 := a0 + float64(n)/float64(rate)
	video := times[len(times)-1] - t0
	if f.WindowMS != 0 {
		video = f.WindowMS / 1000
	}
	overlap := math.Max(0, math.Min(video, a1)-math.Max(0, a0))
	return newObject().set("audio_start_s", py(observe.Round(a0, 3))).set("audio_end_s", py(observe.Round(a1, 3))).set("video_s", py(observe.Round(video, 3))).
		set("overlap_s", py(observe.Round(overlap, 3))).set("epoch_monotonic_ns", epoch).set("basis", "seconds from the take's first frame on the device CLOCK_MONOTONIC"), overlap, true
}

func muxFailure(err error) *service.Failure {
	return fail("tool-failed", "mux failed: "+err.Error()).With("next", encode("frostline doctor --host   (is ffmpeg installed?), then frostline audio --window 1"))
}

// muxAudio is the mux of frostline_audio.mux: the take's frames sampled onto an fps grid (each slot shows the newest frame at its
// time) and the audio placed by its epoch on the same clock, trimmed or delayed, never resampled; the MP4 goes to the caller.
func (v *Verbs) muxAudio(ctx context.Context, m *mediaCall, a *schema.AudioArgs, out *object, files tarFiles, ident *takeIdent, wav ports.LogFile, meta audio.Meta, fps int64) *service.Failure {
	framesFile := files["frames.json"]
	if framesFile == nil {
		return muxFailure(errors.New("no frames.json in the take"))
	}
	var fj takeFrames
	if info, serr := framesFile.Stat(); serr != nil || info.Size() > maxFramesJSON {
		return muxFailure(errors.New("frames.json is larger than 32 MB"))
	}
	body, _ := io.ReadAll(io.NewSectionReader(framesFile, 0, maxFramesJSON))
	var all map[string]json.RawMessage
	if err := json.Unmarshal(body, &fj); err != nil || json.Unmarshal(body, &all) != nil {
		return muxFailure(errors.New("frames.json is not a frame list"))
	}
	fj.Rows = all["frames"]
	window, overlap, ok := muxWindow(&fj, meta, wav.Size())
	if want := ident.Epoch; want != 0 && ok {
		if got, _ := meta.Epoch("monotonic_ns"); float64(got) != want {
			return fail("mismatch", fmt.Sprintf("this audio capture is not the one the take was recorded with (capture epoch %d, take %d): "+
				"mux while the take's session is up, or use the take's own video.mkv", got, int64(want))).With("window", encode(window)).With("dir", encode(""))
		}
	}
	if ok && overlap <= 0 {
		return fail("mismatch", "the audio capture does not overlap the take").With("window", encode(window))
	}
	ff, err := ffmpegPath()
	if err != nil {
		return muxFailure(err)
	}
	n, rate := meta.Frames(wav.Size())
	wavOut, err := os.CreateTemp("", "frostline-mux-*.wav")
	if err != nil {
		return muxFailure(err)
	}
	defer os.Remove(wavOut.Name()) //nolint:errcheck // a private temp file
	_, werr := wavOut.Write(audio.WAVHeader(n, rate))
	_, cerr := io.Copy(wavOut, io.NewSectionReader(wav, audio.Header, n*4))
	if joined := errors.Join(werr, cerr, wavOut.Close()); joined != nil {
		return muxFailure(joined)
	}
	tmp := wavOut.Name()
	produced, err := os.CreateTemp("", "frostline-mux-*"+filepath.Ext(deref(a.Out)))
	if err != nil {
		return muxFailure(err)
	}
	defer os.Remove(produced.Name()) //nolint:errcheck // a private temp file
	defer func() { _ = produced.Close() }()
	target := produced.Name()
	times, rows, t0 := fj.times()
	if len(times) == 0 {
		return muxFailure(errors.New("no frames"))
	}
	w, h := fj.W, fj.H
	if rows != nil {
		w, h = fj.Width, fj.Height
	}
	if w == 0 || h == 0 {
		w, h = 402, 874
	}
	if w < 1 || h < 1 || w > 8192 || h > 8192 || int64(w)*int64(h) > maxFramePixels {
		return muxFailure(errors.New("the take's frame size is outside 1 to 8192 a side and 16 million pixels"))
	}
	if raw := files["frames.raw"]; raw != nil {
		if info, serr := raw.Stat(); serr != nil || info.Size() < int64(len(times))*int64(w)*int64(h)*4 {
			return muxFailure(errors.New("frames.raw is shorter than the frames it lists"))
		}
	}
	switch strings.ToLower(filepath.Ext(deref(a.Out))) {
	case ".mp4", ".mkv", ".mov":
	default:
		return muxFailure(errors.New("--out must end in .mp4, .mkv or .mov"))
	}
	epoch, have := meta.Epoch("monotonic_ns")
	if !have {
		return muxFailure(errors.New("device.json has no epoch"))
	}
	end := times[len(times)-1] + 1.0/float64(fps)
	aOff := float64(epoch)/1e9 - t0
	slots := int(math.Ceil((end - t0) * float64(fps)))
	if slots < 1 || slots > int(fps)*600 {
		return muxFailure(errors.New("the take is longer than 600 s"))
	}
	if int64(slots)*int64(w)*int64(h)*4 > maxMuxBytes {
		return muxFailure(errors.New("the take's video is larger than 128 GB uncompressed: a lower --fps or a smaller take"))
	}
	filter := fmt.Sprintf("atrim=start=%.6f,asetpts=PTS-STARTPTS", -aOff)
	if aOff >= 0 {
		filter = fmt.Sprintf("adelay=%d:all=1", int64(math.RoundToEven(aOff*1000)))
	}
	cmd := exec.CommandContext(ctx, ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", fmt.Sprintf("%dx%d", w, h), //nolint:gosec // ffmpeg is the box's own
		"-r", strconv.FormatInt(fps, 10), "-i", "-", "-i", tmp, "-filter_complex", "[1:a]"+filter+"[a]", "-map", "0:v", "-map", "[a]", "-c:v", "libx264",
		"-pix_fmt", "yuv420p", "-crf", "20", "-c:a", "aac", "-b:a", "160k", "-t", fmt.Sprintf("%.3f", float64(slots)/float64(fps)), target)
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return muxFailure(err)
	}
	if startErr := cmd.Start(); startErr != nil {
		return muxFailure(startErr)
	}
	source := ""
	frame, ferr := frameSource(files, rows, w, h)
	if ferr != nil {
		_ = stdin.Close()
		_ = cmd.Wait()
		return muxFailure(ferr)
	}
	if rows != nil {
		source = "frostline record (present record, PNG frames)"
		if files["frames.raw"] != nil {
			source = ""
		}
	}
	idx, cur := -1, []byte(nil)
	blank := make([]byte, w*h*4)
	for slot := range slots {
		t := t0 + float64(slot)/float64(fps)
		j := idx
		for j+1 < len(times) && times[j+1] <= t {
			j++
		}
		if j != idx {
			idx = j
			if cur, err = frame(idx); err != nil {
				break
			}
		}
		data := cur
		if data == nil {
			data = blank
		}
		if _, err = stdin.Write(data); err != nil {
			break
		}
	}
	_ = stdin.Close()
	waitErr := cmd.Wait()
	if err != nil {
		return muxFailure(err)
	}
	mux := newObject().set("ok", waitErr == nil).set("path", deref(a.Out)).set("video_s", py(observe.Round(float64(slots)/float64(fps), 3))).
		set("frames", len(times)).set("fps_grid", fps).set("audio_offset_s", py(observe.Round(aOff, 6))).set("clock", "monotonic_ns")
	if source != "" {
		mux.set("source", source)
	}
	if waitErr == nil {
		if f := m.sendFile("out", produced); f != nil {
			return f
		}
	}
	out.set("mux", mux).set("ok", waitErr == nil).set("window", window)
	return nil
}

// frameSource gives the take's frame k as RGBA bytes: from frames.raw, or from frames/NNNNNN.png.
func frameSource(files tarFiles, rows []presentRow, w, h int) (func(int) ([]byte, error), error) {
	if raw := files["frames.raw"]; raw != nil {
		size := int64(w * h * 4)
		return func(k int) ([]byte, error) {
			buf := make([]byte, size)
			if _, err := raw.ReadAt(buf, int64(k)*size); err != nil && !errors.Is(err, io.EOF) {
				return nil, fmt.Errorf("read frame %d: %w", k, err)
			}
			return buf, nil
		}, nil
	}
	if rows == nil {
		return nil, errors.New("the take has no frames.raw")
	}
	return func(k int) ([]byte, error) {
		file := files[fmt.Sprintf("frames/%06d.png", rows[k].I)]
		if file == nil {
			return nil, fmt.Errorf("frame %d is not in the take", k)
		}
		if cfg, cerr := png.DecodeConfig(io.NewSectionReader(file, 0, math.MaxInt32)); cerr != nil || cfg.Width != w || cfg.Height != h {
			return nil, fmt.Errorf("frame %d is not %dx%d", k, w, h)
		}
		img, err := png.Decode(io.NewSectionReader(file, 0, math.MaxInt32))
		if err != nil {
			return nil, fmt.Errorf("decode frame %d: %w", k, err)
		}
		rgba := image.NewNRGBA(image.Rect(0, 0, w, h))
		draw.Draw(rgba, rgba.Bounds(), img, img.Bounds().Min, draw.Src)
		return rgba.Pix, nil
	}, nil
}
