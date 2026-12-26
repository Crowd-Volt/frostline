package inputverbs

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"iter"
	"slices"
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
//	                                                                   first message that names it, with --form 2 soon after
//	                                                                   it (scene_pictures.go); again if a checkpoint had
//	                                                                   dropped it. With --form 2 one of more than 64 KiB
//	                                                                   comes in parts, each a record of its own with other
//	                                                                   records between them: "of" is the PNG's size and
//	                                                                   "from" where this part begins (no "from": at 0). One whose
//	                                                                   PNG would be more than 16 MiB comes at half the size, and
//	                                                                   "w" and "h" say so
//	{"checkpoint":S,"images":["<hex>",...],"bytes":N}                 then a SNAPSHOT of the scene as of seq S, for a viewer
//	                                                                   that joins later (live.py keeps it, never forwards it)
//	{"refused":"bad scene","detail":"...","resyncs":R}                a tap message the host refused: the tap is asked for a
//	                                                                   new SNAPSHOT
//
// stdin takes JSON lines; its end ends the session:
//
//	{"rows_ahead":874}   from now on the app's lists make their rows that many points above and below the screen, so that a
//	                     viewer that moves a list with the finger, ahead of the device, has them (0 to 2000; 0: no longer, as
//	                     at the start). The app is told of a row when it is on the screen, not before
//
// K counts the fls1 records. tag is hello, snapshot, commit, clock or bye; SNAPSHOT and COMMIT carry their seq, contiguous
// from 1 for this call (a SNAPSHOT after a refusal starts the scene again). Node ids and seqs are this host's, and a COMMIT
// carries only what changed (fls1.Viewer): a tap commit that changes nothing is not written. With --form 2 the messages have what form 2 of
// the feed says more (fls1.FormGroups); without it every byte is what it was before there were two. A SNAPSHOT record is also a checkpoint. The
// session ends when the caller's stdin ends, the device's session does, the tap says BYE, or the tap keeps breaking the format.
type Scene struct{ verbs *Verbs }

// Scene returns the scene session handler.
func (v *Verbs) Scene() *Scene { return &Scene{verbs: v} }

const (
	// sceneRowsMost bounds rows_ahead, in points: about two screens each way (rows_ahead.m asked() takes no more)
	sceneRowsMost = 2000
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

	// sceneImagePart is the most bytes of an image one record of form 2 carries (writeBody)
	sceneImagePart = 64 << 10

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
	From       int      `json:"from,omitempty"`
	Of         int      `json:"of,omitempty"`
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
	args, ok := service.TypedArguments(request.Call.Args).(*schema.SceneArgs)
	if !ok {
		return Reply{}, refusal(nextstep.Help("scene"), "scene takes one option, --form")
	}
	form := 1
	if args.Form != nil {
		form = int(*args.Form)
	}
	if request.Call.Stdin == nil || request.Call.Stdout == nil {
		return Reply{}, refusal(nextstep.Help("scene"), "scene needs the caller's stdin and stdout")
	}
	device := model.DeviceID(request.Call.Device)
	obs, err := h.verbs.screens(ctx, device)
	if err != nil {
		return Reply{}, fmt.Errorf("open the screen: %w", err)
	}
	src, err := obs.SceneStream(ctx, form)
	if err != nil {
		return Reply{}, fmt.Errorf("open the scene stream: %w", err)
	}
	defer func() { _ = src.Close() }()
	geometry := obs.Geometry()
	s := newSceneSession(request.Call.Stdout, form)
	defer s.stop()
	one := 1
	width, height := uint64(max(0, geometry.Width)), uint64(max(0, geometry.Height)) //nolint:gosec // clamped at 0
	if werr := s.write(&sceneRecord{Scene: &one, Device: string(device), W: width, H: height}, nil); werr != nil {
		return Reply{}, werr
	}
	session, stop := context.WithCancel(ctx)
	defer stop()
	go func() { // its end is the caller's stop
		readSceneAsks(session, request.Call.Stdin, src)
		stop()
	}()
	checked := make(chan error, 1)
	go func() {
		changed := watchSession(session, obs)
		stop() // the tap says nothing more, and nothing else would wake the reader
		checked <- changed
	}()
	err = s.run(session, src)
	stop()
	if watchErr := <-checked; err == nil || errors.Is(err, context.Canceled) {
		err = watchErr
	}
	s.close()
	ended := "the caller went"
	ok = true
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

// readSceneAsks carries out what the caller writes until stdin ends. A line it does not know is left alone, as kits from before the
// first of these lines leave every line alone.
func readSceneAsks(ctx context.Context, stdin io.Reader, src ports.SceneSource) {
	lines := bufio.NewScanner(stdin)
	for lines.Scan() {
		var ask struct {
			RowsAhead *int `json:"rows_ahead"`
		}
		if json.Unmarshal(lines.Bytes(), &ask) == nil && ask.RowsAhead != nil {
			src.RowsAhead(ctx, min(max(*ask.RowsAhead, 0), sceneRowsMost))
		}
	}
	_, _ = io.Copy(io.Discard, stdin) // a line too long for the scanner ends it, not the caller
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
	// beside makes and writes the images beside the messages, form 2 only (nil: each is written before the message it is for)
	beside *pictures
	// readBack is the decoder's limits a checkpoint must pass (fls1.DefaultLimits, a viewer's; tests lower them)
	readBack *fls1.Limits
	// hold keeps a large image until the message that names it, and the images of a layer that keeps changing (scene_hold.go)
	hold *imageHold
	// going is the images whose parts are being written now, under mu: a second write of one would lay its parts between them
	going map[fls1.Hash]struct{}
	errs  []time.Time // refusals within the window
	kept  kept        // the PNGs written last, under mu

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

func newSceneSession(w io.Writer, form int) *sceneSession {
	s := &sceneSession{w: w, mirror: fls1.NewMirror(), viewer: fls1.NewViewer(), sent: map[fls1.Hash]struct{}{}, dropped: map[fls1.Hash]struct{}{},
		going:    map[fls1.Hash]struct{}{},
		readBack: &fls1.DefaultLimits, askAgain: sceneAskAgain,
		checkpointMin: sceneCheckpointMin, checkpointCommits: sceneCheckpointCommits, hold: newImageHold(), kept: kept{most: keptMostBytes}}
	if s.viewer.Form = form; form >= 2 {
		s.beside, s.hold.from = newPictures(s.writePNG), 0
	}
	return s
}

// stop ends what works beside the session.
func (s *sceneSession) stop() {
	s.close()
	if s.beside != nil {
		s.beside.stop()
	}
}

func (s *sceneSession) close() {
	s.mu.Lock()
	s.closed = true
	s.mu.Unlock()
}

func (s *sceneSession) write(head *sceneRecord, body ...[]byte) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.writeLocked(head, body...)
}

// writeLocked writes one record, its body in the pieces it lies in, under mu.
func (s *sceneSession) writeLocked(head *sceneRecord, body ...[]byte) error {
	for _, b := range body {
		head.Bytes += len(b)
	}
	line, err := json.Marshal(head)
	if err != nil {
		return fmt.Errorf("encode a scene record: %w", err)
	}
	if s.closed {
		return errLiveClosed
	}
	if _, err := s.w.Write(append(line, '\n')); err != nil {
		return fmt.Errorf("write a scene record: %w", err)
	}
	for _, b := range body {
		if len(b) == 0 {
			continue
		}
		if _, err := s.w.Write(b); err != nil {
			return fmt.Errorf("write a scene record: %w", err)
		}
	}
	return nil
}

// run reads the tap until ctx ends, the tap says BYE or it keeps breaking the format.
func (s *sceneSession) run(ctx context.Context, src ports.SceneSource) error {
	if s.beside != nil { // the end does not wait until a slow caller has made room for the picture that comes
		defer context.AfterFunc(ctx, s.beside.halt)()
	}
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
		if err := s.show(snap.Ops, func() error {
			return s.message(snap, func(b []byte) { s.snapshotBytes, s.sinceBytes, s.sinceCommits = len(b), 0, 0 })
		}); err != nil {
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
		if err := s.show(ops, func() error {
			if len(ops) == 0 { // the tap described the same scene again
				return nil
			}
			s.seq++
			return s.message(fls1.Commit{Seq: s.seq, Media: m.Media, Ops: ops}, func(b []byte) { s.sinceBytes += len(b); s.sinceCommits++ })
		}); err != nil || len(ops) == 0 {
			return err
		}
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
		if s.beside != nil {
			if err := s.beside.finish(); err != nil {
				return err
			}
		}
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

// show writes a scene message with the images its ops name: before it, or in form 2 after it, made beside the messages.
func (s *sceneSession) show(ops []fls1.Op, message func() error) error {
	images := s.hold.place(ops)
	if s.beside == nil {
		if err := errors.Join(s.writeImages(images), s.writeAgain(ops)); err != nil {
			return err
		}
	}
	if err := message(); err != nil || s.beside == nil {
		return err
	}
	return errors.Join(s.writeImages(images), s.writeAgain(ops))
}

// writeAgain writes the images among ops that every viewer has freed. The tap sends an image once per stream, so it does not
// offer one again by itself: it comes from the PNGs written last, else the tap is asked for everything (missing). An image this
// call never sent is not asked for (the tap could not send it), nor one a layer waits for (it is on its way).
func (s *sceneSession) writeAgain(ops []fls1.Op) error {
	if len(s.dropped) == 0 {
		return nil
	}
	for _, op := range ops {
		p, ok := op.(fls1.PropsOp)
		if !ok {
			continue
		}
		for h, waits := range namedImages(&p) {
			if _, gone := s.dropped[h]; !gone {
				continue
			}
			s.mu.Lock()
			png, ok := s.kept.pngs[h]
			s.mu.Unlock()
			if !ok {
				s.missing = s.missing || !waits
				continue
			}
			s.sends(h)
			if err := s.writeBody(h, png); err != nil {
				return err
			}
		}
	}
	return nil
}

// namedImages is the images a layer's properties name, each with whether the layer only waits for it.
func namedImages(p *fls1.PropsOp) iter.Seq2[fls1.Hash, bool] {
	return func(yield func(fls1.Hash, bool) bool) {
		if p.Has(fls1.GContents) && p.Contents.Kind == fls1.ContentsImage && !yield(p.Contents.Hash, false) {
			return
		}
		if p.Has(fls1.GWaits) && p.Waits.Kind == fls1.ContentsImage {
			yield(p.Waits.Hash, true)
		}
	}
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
	if m.Format != fls1.FormatRGBA8 && m.Format != fls1.FormatA8 {
		return refuse(fmt.Errorf("%w: image format %d is not sent in v1", fls1.ErrEnum, m.Format))
	}
	if s.hold.take(m) {
		return nil // written with the message that names it, or held while its layer moves
	}
	return s.writeImages([]fls1.RawImage{m})
}

// writeImages writes checked images, each once, as PNGs: now, or in form 2 beside the messages.
func (s *sceneSession) writeImages(ms []fls1.RawImage) error {
	ms = slices.DeleteFunc(ms, func(m fls1.RawImage) bool {
		_, done := s.sent[m.Hash]
		if !done {
			s.sends(m.Hash)
		}
		return done
	})
	if s.beside != nil {
		return s.beside.add(ms)
	}
	for _, m := range ms {
		png, err := scenePNG(m)
		if err != nil {
			return refuse(err)
		}
		if err := s.writePNG(m.Hash, png); err != nil {
			return err
		}
	}
	return nil
}

// sends counts an image as one the viewers hold from now on.
func (s *sceneSession) sends(h fls1.Hash) {
	if len(s.sent) >= sceneSentImages {
		clear(s.sent)
	}
	s.sent[h] = struct{}{}
	delete(s.dropped, h)
	s.images++
}

// writePNG writes an image's record and keeps it for a while. In form 2 it is called beside the session.
func (s *sceneSession) writePNG(h fls1.Hash, png *keptPNG) error {
	if err := s.writeBody(h, png); err != nil {
		return err
	}
	s.mu.Lock()
	s.kept.put(h, png)
	s.mu.Unlock()
	return nil
}

// writeBody writes an image's PNG: in one record, or in form 2 in parts, so that a message never waits for more than one part. A
// photo's PNG is 5 MB, and on its way to the caller every message behind it was 120 to 140 ms late (MEASURED 12-24).
func (s *sceneSession) writeBody(h fls1.Hash, png *keptPNG) error {
	if s.beside == nil || len(png.blocks) <= 1 {
		return s.write(png.head(h), png.blocks...)
	}
	for i, part := range png.blocks {
		head := &sceneRecord{Img: h.String()}
		if i == 0 {
			head = png.head(h)
		}
		head.From, head.Of = i*sceneImagePart, png.size
		if on, err := s.writePart(h, head, part); err != nil || on {
			return err
		}
	}
	return nil
}

// writePart writes one part of an image. A feed that starts over can ask for an image whose parts are still being written: that write
// is the one, on, and its last part comes after whatever asked. So its end is noted under the lock its last part is written with.
func (s *sceneSession) writePart(h fls1.Hash, head *sceneRecord, part []byte) (on bool, err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if head.From == 0 {
		if _, on := s.going[h]; on {
			return true, nil
		}
		s.going[h] = struct{}{}
	}
	if err = s.writeLocked(head, part); err != nil || head.From+len(part) == head.Of {
		delete(s.going, h)
	}
	return false, err
}
