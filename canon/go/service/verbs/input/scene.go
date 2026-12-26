package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"image/png"
	"io"
	"sync"
	"time"

	"frostline/domain/fls1"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Scene serves `scene`: a held session for a drawn viewer. stdout carries the device's Core Animation scene as the device's
// scene tap writes it (docs/scene/FLS1.md), every message decoded under the format's caps, checked against a mirror of the
// scene and written again by this host, so no guest byte reaches the viewer unread. The tap works only while this verb runs:
// it beats the tap's demand page, and the beat stops with the call.
//
// stdout is records. A record is one JSON line; a line with "bytes": N is followed by exactly N bytes:
//
//	{"scene":1,"device":"a","w":402,"h":874}                          first, once (w, h: the display in interface points)
//	{"fls1":K,"tag":"commit","seq":S,"bytes":N}                        then N bytes: one FLS1 message, its length field included
//	{"fls1":K,"tag":"snapshot","seq":S,"images":["<hex>",...],"why":"...","bytes":N}   a SNAPSHOT names the images its scene
//	                                                                   uses, and says why the scene starts over (no why:
//	                                                                   another reader asked, or the tap itself)
//	{"img":"<32 hex>","format":0,"w":W,"h":H,"type":"image/png","bytes":N}   then a PNG (FLS1 section 6), before the
//	                                                                   first message that names it; again if
//	                                                                   a checkpoint had dropped it
//	{"checkpoint":S,"images":["<hex>",...],"bytes":N}                 then a SNAPSHOT of the scene as of seq S, for a viewer
//	                                                                   that joins later (live.py keeps it, never forwards it)
//	{"refused":"bad scene","detail":"...","resyncs":R}                a tap message the host refused: the tap is asked for a
//	                                                                   new SNAPSHOT
//
// K counts the fls1 records. tag is hello, snapshot, commit, clock or bye; SNAPSHOT and COMMIT carry their seq, contiguous
// from 1 for this call (a SNAPSHOT after a refusal starts the scene again). Node ids and seqs are this host's, and a COMMIT
// carries only what changed (fls1.Viewer): a tap commit that changes nothing is not written. A SNAPSHOT record is also a checkpoint. The
// session ends when the caller's stdin ends, the device's session does, the tap says BYE, or the tap keeps breaking the format.
type Scene struct{ verbs *Verbs }

// Scene returns the scene session handler.
func (v *Verbs) Scene() *Scene { return &Scene{verbs: v} }

const (
	// sceneRefusals within sceneRefusalWindow end the session: a tap that keeps breaking the format is not asked again.
	sceneRefusals      = 20
	sceneRefusalWindow = time.Minute
	// a checkpoint is written once the records since the last one pass max(sceneCheckpointMin, 2x the last snapshot) or
	// sceneCheckpointCommits commits, so a late viewer's catch-up stays small
	sceneCheckpointMin     = 256 << 10
	sceneCheckpointCommits = 600
	// sceneAskAgain: a scene that shows an image again after a checkpoint dropped it asks the tap for a SNAPSHOT, which
	// brings every image, at most this often
	sceneAskAgain = time.Second
	// sceneSentImages bounds the hashes remembered as sent, and as dropped; past it the set starts again (a repeat costs one
	// PNG; a forgotten drop leaves that image to the frames until the next SNAPSHOT)
	sceneSentImages = 1 << 16
	// sceneCheckpointShare: a checkpoint due to sceneCheckpointCommits alone waits until the commits since the last one are
	// worth 1/sceneCheckpointShare of the scene, so a checkpoint's bytes stay within that multiple of the bytes that came in
	// (SEC re-check N5: 600 one-op commits made a 15 MB scene write its whole self again)
	sceneCheckpointShare = 16
	// sceneHeaderImages bounds the image names one record header carries: 4096 names are about 143 KiB of JSON, well under a
	// relay's line cap (live.py MAX_LINE, 1 MiB). A scene naming more is refused, as a SNAPSHOT or checkpoint a relay could
	// not frame (SEC re-check N1).
	sceneHeaderImages = 4096

	// what this session asks the tap for a SNAPSHOT for (the SNAPSHOT's why)
	whyRefused = "a message was refused"
	whyDropped = "an image is needed again"
)

// sceneTag names the tags a tap sends on to a viewer (handle refuses the rest).
func sceneTag(t fls1.Tag) string {
	switch t { //nolint:exhaustive // the rest never reach a record
	case fls1.TagHello:
		return "hello"
	case fls1.TagSnapshot:
		return "snapshot"
	case fls1.TagCommit:
		return "commit"
	case fls1.TagClock:
		return "clock"
	case fls1.TagBye:
		return "bye"
	default:
		return ""
	}
}

// sceneRecord is one record header.
type sceneRecord struct { //nolint:govet // wire key order
	Scene      *int     `json:"scene,omitempty"`
	FLS1       *int     `json:"fls1,omitempty"`
	Tag        string   `json:"tag,omitempty"`
	Seq        *uint32  `json:"seq,omitempty"`
	Img        string   `json:"img,omitempty"`
	Format     *uint8   `json:"format,omitempty"`
	Checkpoint *uint32  `json:"checkpoint,omitempty"`
	Images     []string `json:"images,omitempty"`
	Why        string   `json:"why,omitempty"`
	Refused    string   `json:"refused,omitempty"`
	Detail     string   `json:"detail,omitempty"`
	Resyncs    *int     `json:"resyncs,omitempty"`
	Device     string   `json:"device,omitempty"`
	Type       string   `json:"type,omitempty"`
	W          uint64   `json:"w,omitempty"`
	H          uint64   `json:"h,omitempty"`
	Bytes      int      `json:"bytes,omitempty"`
}

// sceneReply is the session's last word.
type sceneReply struct { //nolint:govet // wire key order
	OK          bool   `json:"ok"`
	Messages    int    `json:"messages"`
	Images      int    `json:"images"`
	Checkpoints int    `json:"checkpoints"`
	Refused     int    `json:"refused"`
	Ended       string `json:"ended"`
	footer
}

var errSceneBye = errors.New("the tap ended the stream")

// Handle runs the session until the caller's stdin ends (the caller goes), the device's session ends or the tap stops.
func (h *Scene) Handle(ctx context.Context, request Request) (Reply, error) {
	if _, ok := service.TypedArguments(request.Call.Args).(*schema.SceneArgs); !ok {
		return Reply{}, refusal(nextstep.Help("scene"), "scene takes no arguments")
	}
	if request.Call.Stdin == nil || request.Call.Stdout == nil {
		return Reply{}, refusal(nextstep.Help("scene"), "scene needs the caller's stdin and stdout")
	}
	device := model.DeviceID(request.Call.Device)
	obs, err := h.verbs.screens(ctx, device)
	if err != nil {
		return Reply{}, fmt.Errorf("open the screen: %w", err)
	}
	src, err := obs.SceneStream(ctx)
	if err != nil {
		return Reply{}, fmt.Errorf("open the scene stream: %w", err)
	}
	defer func() { _ = src.Close() }()
	geometry := obs.Geometry()
	s := newSceneSession(request.Call.Stdout)
	one := 1
	width, height := uint64(max(0, geometry.Width)), uint64(max(0, geometry.Height)) //nolint:gosec // clamped at 0
	if werr := s.write(&sceneRecord{Scene: &one, Device: string(device), W: width, H: height}, nil); werr != nil {
		return Reply{}, werr
	}
	session, stop := context.WithCancel(ctx)
	defer stop()
	go func() { // nothing is read from stdin: its end is the caller's stop
		_, _ = io.Copy(io.Discard, request.Call.Stdin)
		stop()
	}()
	checked := make(chan error, 1)
	go func() { checked <- watchSession(session, obs) }()
	err = s.run(session, src)
	stop()
	if watchErr := <-checked; err == nil || errors.Is(err, context.Canceled) {
		err = watchErr
	}
	s.close()
	ended := "the caller went"
	ok := true
	switch {
	case errors.Is(err, errSceneBye):
		ended = err.Error()
	case err != nil && !errors.Is(err, context.Canceled):
		ended, ok = err.Error(), false
	}
	body := &sceneReply{OK: ok, Messages: s.messages, Images: s.images, Checkpoints: s.checkpoints, Refused: s.refused, Ended: ended}
	body.end(&footer{Command: "scene", Millis: tenth(float64(time.Since(request.Start)) / float64(time.Millisecond))})
	return Reply{Body: body, Text: fmt.Sprintf("✓ scene · messages %d, images %d, refused %d (%s)", s.messages, s.images,
		s.refused, ended)}, nil
}

// watchSession returns when the device's session is no longer the one the observer opened, or when ctx ends.
// It is a keepalive's check: the scene ring gives no event when the device behind it goes.
func watchSession(ctx context.Context, obs ports.Observer) error {
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	var changed error
	sampler.Heartbeat(ctx, sampler.Keepalive, liveCheck, func() {
		if err := obs.Check(ctx); err != nil && ctx.Err() == nil {
			changed = fmt.Errorf("the device's session changed: %w", err)
			stop()
		}
	})
	return changed
}

// sceneSession is one call's stream: the mirror its messages are checked against, the images already sent, the counts.
type sceneSession struct {
	asked  time.Time // when the tap was last asked for a dropped image
	why    string    // why the scene last started over (ports.SceneSource.Why)
	w      io.Writer
	mirror *fls1.Mirror
	// viewer names the mirror's nodes for the viewers and cuts each commit down to what changed
	viewer *fls1.Viewer
	// sent is the images a late viewer still holds: live.py keeps only those the newest SNAPSHOT or checkpoint names, so an
	// image it no longer names moves to dropped, and is written again when the tap sends it again
	sent, dropped map[fls1.Hash]struct{}
	// readBack is the decoder's limits a checkpoint must pass (fls1.DefaultLimits, a viewer's; tests lower them)
	readBack *fls1.Limits
	// hold keeps a large image until the message that names it, and the images of a layer that keeps changing (scene_hold.go)
	hold *imageHold
	errs []time.Time // refusals within the window

	checkpointMin, checkpointCommits        int // sceneCheckpointMin, sceneCheckpointCommits (tests lower them)
	sinceBytes, sinceCommits, snapshotBytes int
	messages, images, checkpoints, refused  int
	resyncs                                 int
	askAgain                                time.Duration // sceneAskAgain (tests lower it)

	mu     sync.Mutex
	seq    uint32 // the last SNAPSHOT/COMMIT seq written: this host's own count
	tapSeq uint32 // the last one the tap sent
	closed bool
	bye    bool // the tap said BYE
	// missing: the scene shows a dropped image: ask the tap, askAgain after the last time
	missing bool
}

func newSceneSession(w io.Writer) *sceneSession {
	return &sceneSession{w: w, mirror: fls1.NewMirror(), viewer: fls1.NewViewer(), sent: map[fls1.Hash]struct{}{}, dropped: map[fls1.Hash]struct{}{},
		readBack: &fls1.DefaultLimits, askAgain: sceneAskAgain,
		checkpointMin: sceneCheckpointMin, checkpointCommits: sceneCheckpointCommits, hold: newImageHold()}
}

func (s *sceneSession) close() {
	s.mu.Lock()
	s.closed = true
	s.mu.Unlock()
}

func (s *sceneSession) write(head *sceneRecord, body []byte) error {
	if body != nil {
		head.Bytes = len(body)
	}
	line, err := json.Marshal(head)
	if err != nil {
		return fmt.Errorf("encode a scene record: %w", err)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed {
		return errLiveClosed
	}
	if _, err := s.w.Write(append(line, '\n')); err != nil {
		return fmt.Errorf("write a scene record: %w", err)
	}
	if len(body) > 0 {
		if _, err := s.w.Write(body); err != nil {
			return fmt.Errorf("write a scene record: %w", err)
		}
	}
	return nil
}

// run reads the tap until ctx ends, the tap says BYE or it keeps breaking the format.
func (s *sceneSession) run(ctx context.Context, src ports.SceneSource) error {
	for {
		frame, err := src.Next(ctx)
		if err != nil {
			return err //nolint:wrapcheck // the caller's own end, or the reader's named failure
		}
		s.why = src.Why()
		if err := s.handle(ctx, frame); err != nil {
			var refused *sceneRefusal
			if !errors.As(err, &refused) {
				return err
			}
			if err := s.refuse(ctx, src, refused.err); err != nil {
				return err
			}
		}
		if s.ended() {
			return errSceneBye
		}
		if s.missing && time.Since(s.asked) >= s.askAgain {
			s.missing, s.asked = false, time.Now()
			s.resyncs++
			src.Resync(ctx, whyDropped)
		}
	}
}

// sceneRefusal is a tap message the host does not pass on.
type sceneRefusal struct{ err error }

func (r *sceneRefusal) Error() string { return r.err.Error() }

func refuse(err error) error { return &sceneRefusal{err: err} }

// refuse records a refusal, asks the tap for a new SNAPSHOT and ends the session when they come too often.
func (s *sceneSession) refuse(ctx context.Context, src ports.SceneSource, err error) error {
	s.refused++
	s.resyncs++
	now := time.Now()
	kept := s.errs[:0]
	for _, at := range s.errs {
		if now.Sub(at) < sceneRefusalWindow {
			kept = append(kept, at)
		}
	}
	kept = append(kept, now)
	s.errs = kept
	s.mirror = fls1.NewMirror()
	src.Resync(ctx, whyRefused)
	class, detail := "bad message", err.Error()
	var de *fls1.DecodeError
	if errors.As(err, &de) {
		class, detail = de.Class.Error(), de.Detail
	}
	resyncs := s.resyncs
	if werr := s.write(&sceneRecord{Refused: class, Detail: detail, Resyncs: &resyncs}, nil); werr != nil {
		return werr
	}
	if len(s.errs) >= sceneRefusals {
		return fmt.Errorf("the device's scene tap broke the format %d times in %v (last: %w)", len(s.errs), sceneRefusalWindow, err)
	}
	return nil
}

// ended says a BYE was written.
func (s *sceneSession) ended() bool { return s.bye }

// handle checks one framed tap message and writes what the viewer gets of it. A mirror that stops because ctx ended ends the
// session; any other break is a refusal.
func (s *sceneSession) handle(ctx context.Context, frame []byte) error {
	if len(frame) < 5 {
		return refuse(fmt.Errorf("%w: a frame of %d bytes", fls1.ErrTruncated, len(frame)))
	}
	msg, err := fls1.Decode(frame[4:], &fls1.DefaultLimits)
	if err != nil {
		return refuse(err)
	}
	switch m := msg.(type) {
	case fls1.RawImage:
		return s.image(m)
	case fls1.Snapshot:
		if err := s.apply(ctx, m); err != nil {
			return err
		}
		s.tapSeq = m.Seq
		s.seq++
		snap := s.viewer.Snapshot(s.mirror, s.seq)
		s.hold.reset() // the hold counts changes by the viewer's ids, which a snapshot names anew
		if err := s.writeImages(s.hold.place(snap.Ops)); err != nil {
			return err
		}
		if err := s.message(snap, func(b []byte) { s.snapshotBytes, s.sinceBytes, s.sinceCommits = len(b), 0, 0 }); err != nil {
			return err
		}
		s.prune()
		s.missing = false
		for _, h := range s.mirror.Images() { // the tap sent what it can of these: asking again would bring no more
			delete(s.dropped, h)
		}
		return nil
	case fls1.Commit:
		if m.Seq != s.tapSeq+1 && s.mirror.Ready() {
			return refuse(&fls1.DecodeError{Class: fls1.ErrScene, Offset: -1,
				Detail: fmt.Sprintf("commit %d came after %d: one was lost", m.Seq, s.tapSeq)})
		}
		if err := s.apply(ctx, m); err != nil {
			return err
		}
		s.tapSeq = m.Seq
		// The tap names a layer by its render object, which Core Animation replaces each time the layer changes: only the
		// viewer's ids stay with a layer, so the hold looks at the viewer's ops.
		ops := s.viewer.Commit(s.mirror)
		if err := s.writeImages(s.hold.place(ops)); err != nil {
			return err
		}
		if len(ops) == 0 { // the tap described the same scene again
			return nil
		}
		s.seq++
		if err := s.message(fls1.Commit{Seq: s.seq, Media: m.Media, Ops: ops}, func(b []byte) { s.sinceBytes += len(b); s.sinceCommits++ }); err != nil {
			return err
		}
		s.missing = s.missing || s.showsDropped(m)
		if err := s.writeImages(s.hold.rested()); err != nil {
			return err
		}
		return s.checkpoint()
	case fls1.Hello, fls1.Clock:
		// a CLOCK comes at least once a second, a still screen too: what rests, and what nothing named within holdUnnamed
		if err := s.writeImages(append(s.hold.place(nil), s.hold.rested()...)); err != nil {
			return err
		}
		return s.message(m, nil)
	case fls1.Bye:
		if err := s.message(m, nil); err != nil {
			return err
		}
		s.bye = true
		return nil
	default:
		return refuse(fmt.Errorf("%w: tag %#x is not the tap's", fls1.ErrTag, uint8(fls1.TagOf(msg))))
	}
}

// apply applies a scene message to the mirror: a broken scene is a refusal, a call that ended is the session's end.
func (s *sceneSession) apply(ctx context.Context, m fls1.Message) error {
	err := s.mirror.Apply(ctx, m)
	if err != nil && ctx.Err() != nil {
		return fmt.Errorf("the scene call ended: %w", err)
	}
	if err != nil {
		return refuse(err)
	}
	return nil
}

// message writes one validated message, encoded again by this host.
func (s *sceneSession) message(m fls1.Message, wrote func([]byte)) error {
	b, err := fls1.AppendFrame(nil, m)
	if err != nil {
		return fmt.Errorf("encode a scene message: %w", err)
	}
	head := &sceneRecord{Tag: sceneTag(fls1.TagOf(m))}
	switch x := m.(type) {
	case fls1.Snapshot:
		head.Seq, head.Why = &x.Seq, s.why
		names, err := s.imageNames() // a SNAPSHOT is a checkpoint too: a relay keeps the images it names
		if err != nil {
			return err
		}
		head.Images = names
	case fls1.Commit:
		head.Seq = &x.Seq
	}
	s.messages++
	n := s.messages
	head.FLS1 = &n
	if err := s.write(head, b); err != nil {
		return err
	}
	if wrote != nil {
		wrote(b)
	}
	return nil
}

// checkpoint writes a SNAPSHOT of the mirror once the commits since the last one are worth more than it, or once there are
// sceneCheckpointCommits of them worth 1/sceneCheckpointShare of it. A checkpoint that cannot be framed, or that a viewer's
// decoder would refuse (its decoded size), is a refusal: the tap is asked for a new SNAPSHOT and the session goes on
// Writing and reading it back costs at most sceneCheckpointShare times the commits since the last one.
func (s *sceneSession) checkpoint() error {
	due := s.sinceBytes >= max(s.checkpointMin, 2*s.snapshotBytes) ||
		s.sinceCommits >= s.checkpointCommits && s.sinceBytes*sceneCheckpointShare >= s.snapshotBytes
	if !due {
		return nil
	}
	snap := s.viewer.Scene(s.mirror, s.seq)
	b, err := fls1.AppendFrame(nil, snap)
	if err == nil {
		_, err = fls1.Decode(b[4:], s.readBack)
	}
	if err != nil {
		return refuse(&fls1.DecodeError{Class: fls1.ErrScene, Offset: -1, Detail: "the scene cannot be checkpointed: " + err.Error()})
	}
	names, err := s.imageNames()
	if err != nil {
		return err
	}
	seq := s.seq
	if err := s.write(&sceneRecord{Checkpoint: &seq, Images: names}, b); err != nil {
		return err
	}
	s.checkpoints++
	s.snapshotBytes, s.sinceBytes, s.sinceCommits = len(b), 0, 0
	s.prune()
	return nil
}

// prune moves the images the scene no longer names from sent to dropped: the SNAPSHOT or checkpoint just written makes every
// relay and viewer free them.
func (s *sceneSession) prune() {
	named := map[fls1.Hash]struct{}{}
	for _, h := range s.mirror.Images() {
		named[h] = struct{}{}
	}
	for h := range s.sent {
		if _, ok := named[h]; ok {
			continue
		}
		delete(s.sent, h)
		if len(s.dropped) >= sceneSentImages {
			clear(s.dropped)
		}
		s.dropped[h] = struct{}{}
	}
}

// showsDropped says a commit shows an image every viewer has freed. The tap sends an image once per stream, so it does not
// offer this one again by itself; an image this call never sent is not asked for (the tap could not send it).
func (s *sceneSession) showsDropped(m fls1.Commit) bool {
	for _, op := range m.Ops {
		p, ok := op.(fls1.PropsOp)
		if !ok || !p.Has(fls1.GContents) || p.Contents.Kind != fls1.ContentsImage {
			continue
		}
		if _, gone := s.dropped[p.Contents.Hash]; gone {
			return true
		}
	}
	return false
}

// imageNames is the hashes of the images the mirror's scene names, in hex. Past sceneHeaderImages it is a refusal: the
// record header would outgrow a relay's line.
func (s *sceneSession) imageNames() ([]string, error) {
	hashes := s.mirror.Images()
	if len(hashes) > sceneHeaderImages {
		return nil, refuse(&fls1.DecodeError{Class: fls1.ErrCap, Offset: -1,
			Detail: fmt.Sprintf("the scene names %d images; a record names at most %d", len(hashes), sceneHeaderImages)})
	}
	names := make([]string, len(hashes))
	for i, h := range hashes {
		names[i] = h.String()
	}
	return names, nil
}

// image checks a RAWIMAGE's hash against its pixels and writes it once as a PNG.
func (s *sceneSession) image(m fls1.RawImage) error {
	if _, done := s.sent[m.Hash]; done {
		return nil
	}
	if fls1.ImageHash(m.Format, uint32(m.W), uint32(m.H), m.Pixels) != m.Hash { //nolint:gosec // w, h <= ImageSide (decoded)
		return refuse(fmt.Errorf("%w: image %s: its pixels hash otherwise", fls1.ErrShape, m.Hash))
	}
	if s.hold.take(m) {
		return nil // written before the message that names it, or held while its layer moves
	}
	return s.writeImage(m)
}

func (s *sceneSession) writeImages(ms []fls1.RawImage) error {
	for _, m := range ms {
		if _, done := s.sent[m.Hash]; done {
			continue
		}
		if err := s.writeImage(m); err != nil {
			return err
		}
	}
	return nil
}

// writeImage writes a checked image once as a PNG.
func (s *sceneSession) writeImage(m fls1.RawImage) error {
	body, err := scenePNG(m)
	if err != nil {
		return refuse(err)
	}
	if len(s.sent) >= sceneSentImages {
		clear(s.sent)
	}
	s.sent[m.Hash] = struct{}{}
	delete(s.dropped, m.Hash)
	format := m.Format
	if err := s.write(&sceneRecord{Img: m.Hash.String(), Format: &format, W: m.W, H: m.H, Type: "image/png"}, body); err != nil {
		return err
	}
	s.images++
	return nil
}

// scenePNG is a canonical image as FLS1 section 6's PNG: RGBA8 premultiplied becomes straight RGBA, an A8 coverage mask
// becomes white with the coverage as alpha.
func scenePNG(m fls1.RawImage) ([]byte, error) {
	w, h := int(m.W), int(m.H) //nolint:gosec // <= ImageSide (decoded)
	img := image.NewNRGBA(image.Rect(0, 0, w, h))
	switch m.Format {
	case fls1.FormatRGBA8:
		for i := 0; i+3 < len(m.Pixels) && i+3 < len(img.Pix); i += 4 {
			r, g, b, a := m.Pixels[i], m.Pixels[i+1], m.Pixels[i+2], m.Pixels[i+3]
			if a != 0 && a != 255 {
				r, g, b = unpremultiply(r, a), unpremultiply(g, a), unpremultiply(b, a)
			}
			img.Pix[i], img.Pix[i+1], img.Pix[i+2], img.Pix[i+3] = r, g, b, a
		}
	case fls1.FormatA8:
		for i, a := range m.Pixels {
			if 4*i+3 < len(img.Pix) {
				img.Pix[4*i], img.Pix[4*i+1], img.Pix[4*i+2], img.Pix[4*i+3] = 255, 255, 255, a
			}
		}
	default:
		return nil, fmt.Errorf("%w: image format %d is not sent in v1", fls1.ErrEnum, m.Format)
	}
	var buf bytes.Buffer
	enc := png.Encoder{CompressionLevel: png.BestSpeed}
	if err := enc.Encode(&buf, img); err != nil {
		return nil, fmt.Errorf("encode an image: %w", err)
	}
	return buf.Bytes(), nil
}

// unpremultiply is c/a in 8 bits, rounded, at most 255 (a premultiplied value above its alpha is clamped).
func unpremultiply(c, a uint8) uint8 {
	v := (uint32(c)*255 + uint32(a)/2) / uint32(a)
	return uint8(min(v, 255)) //nolint:gosec // clamped
}
