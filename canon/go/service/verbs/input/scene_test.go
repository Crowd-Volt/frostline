package inputverbs

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"image/png"
	"io"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"frostline/domain/fls1"
)

// tapFeed is a scene tap as the ring reader hands it out: whole frames in order, and after a Resync nothing until the next
// HELLO (scenetap.Stream's rule). At the end it returns io.EOF.
type tapFeed struct {
	asked   string // why it was last asked to start over
	why     string // and that of the last HELLO
	frames  [][]byte
	rows    []int // what RowsAhead was asked for
	at      int
	resyncs int
	skip    bool
}

func (f *tapFeed) Next(context.Context) ([]byte, error) {
	for f.at < len(f.frames) {
		b := f.frames[f.at]
		f.at++
		if f.skip && b[4] != byte(fls1.TagHello) {
			continue
		}
		if b[4] == byte(fls1.TagHello) {
			f.why, f.asked = f.asked, ""
		}
		f.skip = false
		return b, nil
	}
	return nil, io.EOF
}

func (f *tapFeed) Resync(_ context.Context, why string) { f.resyncs++; f.skip, f.asked = true, why }
func (f *tapFeed) Why() string                          { return f.why }
func (f *tapFeed) RowsAhead(_ context.Context, n int)   { f.rows = append(f.rows, n) }
func (f *tapFeed) Close() error                         { return nil }

func framed(t testing.TB, msgs ...fls1.Message) [][]byte {
	t.Helper()
	out := make([][]byte, 0, len(msgs))
	for _, m := range msgs {
		b, err := fls1.AppendFrame(nil, m)
		if err != nil {
			t.Fatal(err)
		}
		out = append(out, b)
	}
	return out
}

func fixtureFrames(t testing.TB, route string) [][]byte {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("..", "..", "..", "domain", "fls1", "testdata", route+".fls1")) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	frames, _, err := fls1.ReadTrace(b, nil)
	if err != nil {
		t.Fatal(err)
	}
	out := make([][]byte, 0, len(frames))
	for _, f := range frames {
		out = append(out, append(binaryLength(len(f.Raw)), f.Raw...))
	}
	return out
}

func binaryLength(n int) []byte {
	return []byte{byte(n >> 24), byte(n >> 16), byte(n >> 8), byte(n)}
}

type sceneOut struct {
	heads  []sceneRecord
	bodies [][]byte
}

func readScene(t *testing.T, raw []byte) sceneOut {
	t.Helper()
	r := bufio.NewReader(bytes.NewReader(raw))
	var out sceneOut
	for {
		line, err := r.ReadBytes('\n')
		if errors.Is(err, io.EOF) {
			return out
		}
		var h sceneRecord
		if json.Unmarshal(line, &h) != nil {
			t.Fatalf("not a record: %q", line)
		}
		body := make([]byte, h.Bytes)
		if _, err := io.ReadFull(r, body); err != nil {
			t.Fatalf("short body: %v", err)
		}
		out.heads, out.bodies = append(out.heads, h), append(out.bodies, body)
	}
}

// sceneEnd is how run ended (not an error result, so the session beside it is never taken for nil).
type sceneEnd struct{ err error }

func runScene(t *testing.T, feed *tapFeed, tune func(*sceneSession)) (sceneOut, *sceneSession, sceneEnd) {
	t.Helper()
	return runSceneForm(t, 1, feed, tune)
}

func runSceneForm(t *testing.T, form int, feed *tapFeed, tune func(*sceneSession)) (sceneOut, *sceneSession, sceneEnd) {
	t.Helper()
	var buf bytes.Buffer
	s := newSceneSession(&buf, form)
	defer s.stop()
	if tune != nil {
		tune(s)
	}
	err := s.run(context.Background(), feed)
	if s.beside != nil {
		err = errors.Join(err, s.beside.finish())
	}
	return readScene(t, buf.Bytes()), s, sceneEnd{err}
}

// Every fixture message is passed on in order, tagged, with this host's own seq; what is not a scene message byte for byte.
func TestEveryFixtureMessageIsPassedOnInOrder(t *testing.T) {
	for _, route := range []string{"spring-curves", "drag-coast", "push-pop", "sheet-detent", "glass-overlap"} {
		frames := fixtureFrames(t, route)
		out, s, end := runScene(t, &tapFeed{frames: frames}, nil)
		if err := end.err; !errors.Is(err, io.EOF) {
			t.Fatalf("%s: %v", route, err)
		}
		if s.refused != 0 || len(out.heads) != len(frames) {
			t.Fatalf("%s: %d records for %d frames, %d refused", route, len(out.heads), len(frames), s.refused)
		}
		seq := uint32(0)
		for i, h := range out.heads {
			scene := h.Tag == "commit" || h.Tag == "snapshot"
			if h.FLS1 == nil || *h.FLS1 != i+1 || !scene && !bytes.Equal(out.bodies[i], frames[i]) {
				t.Fatalf("%s record %d: %+v differs from the fixture", route, i, h)
			}
			if scene {
				seq++
			}
			if scene != (h.Seq != nil) || scene && *h.Seq != seq {
				t.Fatalf("%s record %d: tag %s with seq %v, want %d", route, i, h.Tag, h.Seq, seq)
			}
			if (h.Tag == "snapshot") != (h.Images != nil) {
				t.Fatalf("%s record %d: tag %s names images %v", route, i, h.Tag, h.Images)
			}
		}
	}
}

// A tap that describes the same layers again under new ids changes nothing for a viewer: no record, no gap in the seqs. A
// commit lost on the way from the tap is a refusal, whatever the host's own seqs say.
func TestACommitThatChangesNothingIsNotWrittenAndALostOneIsRefused(t *testing.T) {
	layer := func(id uint64, x float32) []fls1.Op {
		return []fls1.Op{fls1.NodeOp{ID: id, Ctx: 1}, fls1.PropsOp{ID: id, Groups: 1 << fls1.GPosition, Position: [2]float32{x, 0}},
			fls1.CtxOp{Ctx: 1, Root: id}}
	}
	frames := framed(t, hello(), scene0(1, layer(1, 5)...),
		fls1.Commit{Seq: 2, Media: 2, Ops: append(layer(2, 5), fls1.DropOp{ID: 1})},
		fls1.Commit{Seq: 3, Media: 3, Ops: append(layer(3, 6), fls1.DropOp{ID: 2})},
		fls1.Commit{Seq: 5, Media: 4, Ops: append(layer(4, 7), fls1.DropOp{ID: 3})},
		hello(), scene0(1, layer(1, 8)...))
	out, s, _ := runScene(t, &tapFeed{frames: frames}, nil)
	var got []string
	for _, h := range out.heads {
		switch {
		case h.Seq != nil:
			got = append(got, fmt.Sprint(h.Tag, *h.Seq))
		case h.Refused != "":
			got = append(got, "refused")
		}
	}
	if want := []string{"snapshot1", "commit2", "refused", "snapshot3"}; !slices.Equal(got, want) {
		t.Fatalf("records %v, want %v", got, want)
	}
	if s.resyncs != 1 {
		t.Fatalf("%d resyncs", s.resyncs)
	}
	m, err := fls1.Decode(out.bodies[2][4:], nil)
	if err != nil {
		t.Fatal(err)
	}
	if c, ok := m.(fls1.Commit); !ok || len(c.Ops) != 1 {
		t.Fatalf("the commit that moves a layer is %+v", m)
	}
}

// A late viewer that takes the last checkpoint and the commits after it ends in the scene of one that saw everything.
func TestACheckpointAndTheCommitsAfterItAreTheWholeScene(t *testing.T) {
	frames := fixtureFrames(t, "drag-coast")
	out, s, end := runScene(t, &tapFeed{frames: frames}, func(s *sceneSession) { s.checkpointMin, s.checkpointCommits = 1, 40 })
	err := end.err
	if !errors.Is(err, io.EOF) || s.checkpoints < 3 {
		t.Fatalf("%d checkpoints, %v", s.checkpoints, err)
	}
	whole, late := fls1.NewMirror(), fls1.NewMirror()
	last := -1
	for i, h := range out.heads {
		if h.Checkpoint != nil {
			last = i
		}
	}
	for i, h := range out.heads {
		if h.Tag != "snapshot" && h.Tag != "commit" && h.Checkpoint == nil {
			continue
		}
		m, err := fls1.Decode(out.bodies[i][4:], nil)
		if err != nil {
			t.Fatal(err)
		}
		if h.Checkpoint == nil {
			if err := whole.Apply(t.Context(), m); err != nil {
				t.Fatal(err)
			}
		}
		if i == last || (i > last && h.Checkpoint == nil) {
			if err := late.Apply(t.Context(), m); err != nil {
				t.Fatalf("record %d after the checkpoint: %v", i, err)
			}
		}
	}
	a, _ := fls1.AppendMessage(nil, whole.Snapshot(1))
	b, _ := fls1.AppendMessage(nil, late.Snapshot(1))
	if !bytes.Equal(a, b) {
		t.Fatal("the checkpoint and its commits are another scene")
	}
	if names := out.heads[last].Images; len(names) != len(whole.Images()) {
		t.Fatalf("the checkpoint names %d images, the scene uses %d", len(names), len(whole.Images()))
	}
}

func scene0(seq uint32, ops ...fls1.Op) fls1.Snapshot {
	return fls1.Snapshot{Seq: seq, Media: 1, DisplayCtx: 1, Ops: ops}
}

func hello() fls1.Hello { return fls1.Hello{Major: 1, Width: 402, Height: 874, Scale: 3, Media: 1} }

// A message that breaks the format or the scene is never passed on: the tap is asked for a SNAPSHOT, and the viewer gets a
// refusal record and then the new scene.
func TestABrokenTapMessageIsRefusedAndTheTapResyncs(t *testing.T) {
	frames := framed(t, hello(), scene0(1, fls1.NodeOp{ID: 1, Ctx: 1}),
		fls1.Commit{Seq: 2, Media: 2, Ops: []fls1.Op{fls1.PropsOp{ID: 9, Groups: 1 << fls1.GOpacity, Opacity: 1}}}, // unknown node
		fls1.Commit{Seq: 3, Media: 3}, // dropped by the reader until the next HELLO
		hello(), scene0(4, fls1.NodeOp{ID: 1, Ctx: 1}), fls1.Commit{Seq: 5, Media: 5, Ops: []fls1.Op{fls1.NodeOp{ID: 2, Ctx: 1}}})
	frames = append(frames, []byte{0, 0, 0, 3, byte(fls1.TagCommit), 1, 2}, []byte{0, 0, 0, 1, 0x7e}) // truncated, unknown tag
	frames = append(frames, framed(t, fls1.Touch{Phase: fls1.TouchBegan, X: 1, Y: 1}, hello(), scene0(6))...)
	feed := &tapFeed{frames: frames}
	out, s, end := runScene(t, feed, nil)
	err := end.err
	if !errors.Is(err, io.EOF) {
		t.Fatal(err)
	}
	var tags, refusals, whys []string
	for _, h := range out.heads {
		if h.Refused != "" {
			refusals = append(refusals, h.Refused)
		} else {
			tags = append(tags, h.Tag)
		}
		if h.Tag == "snapshot" {
			whys = append(whys, h.Why)
		} else if h.Why != "" {
			t.Fatalf("a %q record says why: %q", h.Tag, h.Why)
		}
	}
	if !equalStrings(whys, []string{"", whyRefused, whyRefused}) {
		t.Fatalf("the scenes started for %q", whys)
	}
	want := []string{"hello", "snapshot", "hello", "snapshot", "commit", "hello", "snapshot"}
	if !equalStrings(tags, want) || s.refused != 2 || feed.resyncs != 2 {
		t.Fatalf("passed %v (want %v), refused %v, resyncs %d", tags, want, refusals, feed.resyncs)
	}
	if len(refusals) == 0 || refusals[0] != fls1.ErrScene.Error() {
		t.Fatalf("refusal classes %v", refusals)
	}
	// the truncated frame and the foreign tags were dropped by the reader's resync (skip to HELLO): check them alone
	for name, frame := range map[string][]byte{"truncated": frames[7], "unknown tag": frames[8], "viewer tag": frames[9]} {
		_, s, _ := runScene(t, &tapFeed{frames: append(framed(t, hello(), scene0(1)), frame)}, nil)
		if s.refused != 1 {
			t.Errorf("%s: refused %d", name, s.refused)
		}
	}
}

func equalStrings(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// A tap that keeps breaking the format ends the session.
func TestATapThatKeepsBreakingTheFormatIsEnded(t *testing.T) {
	var frames [][]byte
	for range sceneRefusals + 5 {
		frames = append(frames, framed(t, hello())...)
		frames = append(frames, []byte{0, 0, 0, 1, 0x7e})
	}
	_, s, end := runScene(t, &tapFeed{frames: frames}, nil)
	err := end.err
	if err == nil || errors.Is(err, io.EOF) || s.refused != sceneRefusals {
		t.Fatalf("after %d refusals: %v", s.refused, err)
	}
}

func rawImage(format uint8, w, h uint32, px []byte) fls1.RawImage {
	return fls1.RawImage{Hash: fls1.ImageHash(format, w, h, px), Format: format, W: uint64(w), H: uint64(h), Pixels: px}
}

// An image is sent once, as a straight-alpha PNG of its pixels; an image whose pixels do not hash to its name is refused.
func TestImagesAreHashedByTheHostAndSentOnce(t *testing.T) {
	rgba := rawImage(fls1.FormatRGBA8, 2, 1, []byte{100, 50, 0, 200, 0, 0, 0, 0})
	mask := rawImage(fls1.FormatA8, 2, 1, []byte{0, 128})
	forged := rawImage(fls1.FormatA8, 1, 1, []byte{7})
	forged.Pixels = []byte{8}
	out, s, end := runScene(t, &tapFeed{frames: framed(t, hello(), rgba, mask, rgba, forged, scene0(1))}, nil)
	err := end.err
	if !errors.Is(err, io.EOF) || s.images != 2 || s.refused != 1 {
		t.Fatalf("images %d, refused %d, %v", s.images, s.refused, err)
	}
	for i, h := range out.heads {
		if h.Img == "" {
			continue
		}
		img, err := png.Decode(bytes.NewReader(out.bodies[i]))
		if err != nil || h.Type != "image/png" || h.W != 2 || h.H != 1 {
			t.Fatalf("%+v: %v", h, err)
		}
		straight, ok := img.(*image.NRGBA)
		if !ok {
			t.Fatalf("%T, want straight alpha", img)
		}
		px := straight.Pix // straight alpha, as written
		switch h.Img {
		case rgba.Hash.String(): // 100,50,0 premultiplied by 200/255 is 128,64,0 straight
			if !bytes.Equal(px, []byte{128, 64, 0, 200, 0, 0, 0, 0}) {
				t.Fatalf("rgba pixels %v", px)
			}
		case mask.Hash.String():
			if !bytes.Equal(px, []byte{255, 255, 255, 0, 255, 255, 255, 128}) {
				t.Fatalf("mask pixels %v", px)
			}
		default:
			t.Fatalf("unexpected image %s", h.Img)
		}
	}
}

// BYE is passed on and ends the session.
func TestByeEndsTheSession(t *testing.T) {
	out, _, end := runScene(t, &tapFeed{frames: framed(t, hello(), scene0(1), fls1.Bye{Reason: "pins"}, fls1.Commit{Seq: 2})}, nil)
	err := end.err
	if !errors.Is(err, errSceneBye) || len(out.heads) != 3 || out.heads[2].Tag != "bye" {
		t.Fatalf("%v after %+v", err, out.heads)
	}
}

// SEC-3246 F3: a checkpoint the viewer could not read is a refusal: the tap resyncs and the session goes on.
func TestACheckpointAViewerCannotReadIsARefusalNotTheEnd(t *testing.T) {
	commits := func(from uint32, n int) []fls1.Message {
		var out []fls1.Message
		for i := range n {
			seq := from + uint32(i) //nolint:gosec // a few
			out = append(out, fls1.Commit{Seq: seq, Media: float64(seq),
				Ops: []fls1.Op{fls1.PropsOp{ID: 1, Groups: 1 << fls1.GOpacity, Opacity: 1 / float32(i+2)}}})
		}
		return out
	}
	msgs := append([]fls1.Message{hello(), scene0(1, fls1.NodeOp{ID: 1, Ctx: 1})}, commits(2, 3)...)
	msgs = append(msgs, hello(), scene0(10, fls1.NodeOp{ID: 1, Ctx: 1}))
	msgs = append(msgs, commits(11, 1)...)
	feed := &tapFeed{frames: framed(t, msgs...)}
	out, s, end := runScene(t, feed, func(s *sceneSession) {
		s.checkpointMin, s.checkpointCommits = 0, 2
		small := fls1.DefaultLimits
		small.Decoded = 64 // no SNAPSHOT of a node and its properties reads back under this
		s.readBack = &small
	})
	if !errors.Is(end.err, io.EOF) {
		t.Fatalf("the session ended: %v", end.err)
	}
	var tags []string
	for _, h := range out.heads {
		switch {
		case h.Refused != "":
			tags = append(tags, "refused:"+h.Refused)
		case h.Checkpoint != nil:
			tags = append(tags, "checkpoint")
		default:
			tags = append(tags, h.Tag)
		}
	}
	want := []string{"hello", "snapshot", "commit", "commit", "refused:" + fls1.ErrScene.Error(), "hello", "snapshot", "commit"}
	if !equalStrings(tags, want) || s.refused != 1 || feed.resyncs != 1 || s.checkpoints != 0 {
		t.Fatalf("records %v (want %v), refused %d, resyncs %d", tags, want, s.refused, feed.resyncs)
	}
}

// The scene call's end stops the mirror mid-message, and it is the session's end, not a refusal.
func TestTheCallsEndStopsTheMirrorMidMessage(t *testing.T) {
	ops := []fls1.Op{fls1.NodeOp{ID: 1, Ctx: 1}}
	for range 1 << 16 {
		ops = append(ops, fls1.PropsOp{ID: 1})
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	var buf bytes.Buffer
	s := newSceneSession(&buf, 1)
	err := s.run(ctx, &tapFeed{frames: framed(t, hello(), scene0(1, ops...))})
	if !errors.Is(err, context.Canceled) || s.refused != 0 {
		t.Fatalf("ended with %v after %d refusals", err, s.refused)
	}
}

// imageScene is a SNAPSHOT of n nodes, each showing its own image (the images need not exist: a scene may name any hash).
func imageScene(seq uint32, n int) fls1.Snapshot {
	ops := make([]fls1.Op, 0, 2*n)
	for i := range n {
		id := uint64(i) + 1 //nolint:gosec // a few thousand
		var h fls1.Hash
		h[0], h[1], h[2] = byte(i), byte(i>>8), 0xa5
		ops = append(ops, fls1.NodeOp{ID: id, Ctx: 1},
			fls1.PropsOp{ID: id, Groups: 1 << fls1.GContents,
				Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: h, W: 1, H: 1, Format: fls1.FormatA8}})
	}
	return scene0(seq, ops...)
}

// SEC-scene-delta2 D4: every viewer frees an image once a checkpoint no longer names it. When it comes back the tap does not
// offer it again by itself, so the verb writes it again from the PNGs it kept, else it asks for a SNAPSHOT, and sends the image
// again. An image the tap never sent is not asked for, nor one a SNAPSHOT could not bring back, and the tap is asked at most once
// per askAgain.
func TestAnImageThatLeftAndCameBackIsSentAgain(t *testing.T) {
	img := rawImage(fls1.FormatA8, 2, 1, []byte{0, 128})
	show := func(seq uint32, h fls1.Hash) fls1.Commit {
		return fls1.Commit{Seq: seq, Media: float64(seq), Ops: []fls1.Op{fls1.PropsOp{ID: 1, Groups: 1 << fls1.GContents,
			Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: h, W: 2, H: 1, Format: fls1.FormatA8}}}}
	}
	hide := func(seq uint32) fls1.Commit {
		return fls1.Commit{Seq: seq, Media: float64(seq), Ops: []fls1.Op{fls1.PropsOp{ID: 1, Groups: 1 << fls1.GContents}}}
	}
	node := func(seq uint32) fls1.Snapshot { return scene0(seq, fls1.NodeOp{ID: 1, Ctx: 1}) }
	shown := func(seq uint32, h fls1.Hash) fls1.Snapshot {
		return scene0(seq, append([]fls1.Op{fls1.NodeOp{ID: 1, Ctx: 1}}, show(seq, h).Ops...)...)
	}
	never := fls1.Hash{9}
	start := []fls1.Message{hello(), node(1), img, show(2, img.Hash), hide(3)} // each commit is followed by a checkpoint
	for _, c := range []struct {
		name            string
		then            []fls1.Message
		askAgain        time.Duration
		images, resyncs int
		kept            int
	}{
		{"the tap offers it again", []fls1.Message{img, show(4, img.Hash)}, 0, 2, 0, 0},
		{"the tap does not: kept", []fls1.Message{show(4, img.Hash), hide(5), show(6, img.Hash)}, 0, 3, 0, keptMostBytes},
		{"the tap does not: asked", []fls1.Message{show(4, img.Hash), hello(), img, shown(5, img.Hash), show(6, img.Hash)}, 0, 2, 1, 0},
		{"a SNAPSHOT without it ends the asking", []fls1.Message{show(4, img.Hash), hello(), shown(5, img.Hash), show(6, img.Hash), show(7, img.Hash)}, 0, 1, 1, 0},
		{"never sent: not asked", []fls1.Message{show(4, never), show(5, never)}, 0, 1, 0, keptMostBytes},
		{"asked once per askAgain", []fls1.Message{show(4, img.Hash), hello(), node(5), img, show(6, img.Hash), hide(7), show(8, img.Hash), show(9, img.Hash)}, time.Hour, 2, 1, 0},
	} {
		feed := &tapFeed{frames: framed(t, append(append([]fls1.Message{}, start...), c.then...)...)}
		out, s, end := runScene(t, feed, func(s *sceneSession) {
			s.checkpointMin, s.checkpointCommits, s.askAgain, s.kept.most = 0, 1, c.askAgain, c.kept
		})
		if !errors.Is(end.err, io.EOF) || s.refused != 0 {
			t.Fatalf("%s: ended with %v after %d refusals", c.name, end.err, s.refused)
		}
		if s.images != c.images || feed.resyncs != c.resyncs {
			t.Errorf("%s: images %d (want %d), resyncs %d (want %d)", c.name, s.images, c.images, feed.resyncs, c.resyncs)
		}
		if n := len(slices.DeleteFunc(slices.Clone(out.heads), func(h sceneRecord) bool { return h.Why != whyDropped })); n != c.resyncs {
			t.Errorf("%s: %d scenes say %q, want %d", c.name, n, whyDropped, c.resyncs)
		}
		held := map[string]bool{} // what a relay holds: the images since, and those the newest SNAPSHOT or checkpoint names
		for _, h := range out.heads {
			if h.Img != "" {
				held[h.Img] = true
			}
			if h.Checkpoint != nil || h.Tag == "snapshot" {
				for k := range held {
					if !slices.Contains(h.Images, k) {
						delete(held, k)
					}
				}
			}
		}
		if c.images >= 2 && c.askAgain == 0 && !held[img.Hash.String()] {
			t.Errorf("%s: a late viewer would not get the image", c.name)
		}
	}
}

// SEC re-check N1: a record header never outgrows a relay's line (live.py reads at most 1 MiB of one). A scene naming more
// images than one header carries is refused, as a scene a relay could not be handed, and the tap is asked again.
func TestARecordHeaderNeverOutgrowsARelaysLine(t *testing.T) {
	for _, c := range []struct {
		images  int
		refused bool
	}{{sceneHeaderImages, false}, {sceneHeaderImages + 1, true}} {
		var buf bytes.Buffer
		s := newSceneSession(&buf, 1)
		feed := &tapFeed{frames: framed(t, hello(), imageScene(1, c.images))}
		if err := s.run(context.Background(), feed); !errors.Is(err, io.EOF) {
			t.Fatalf("%d images: the session ended: %v", c.images, err)
		}
		out := readScene(t, buf.Bytes())
		longest, snapshots := 0, 0
		for _, h := range out.heads {
			line, _ := json.Marshal(h)
			longest = max(longest, len(line))
			if h.Tag == "snapshot" {
				snapshots++
				if len(h.Images) != c.images {
					t.Fatalf("%d images: the SNAPSHOT names %d", c.images, len(h.Images))
				}
			}
		}
		if longest > 1<<20 {
			t.Fatalf("%d images: a %d-byte header", c.images, longest)
		}
		if got := s.refused == 1 && snapshots == 0 && feed.resyncs == 1; got != c.refused {
			t.Fatalf("%d images: refused %d, snapshots %d, resyncs %d", c.images, s.refused, snapshots, feed.resyncs)
		}
	}
}

// SEC re-check N5: a checkpoint is the whole scene, so the commits that call one must be worth a share of it. 6000 one-op
// commits on a large scene write at most sceneCheckpointShare times their own bytes in checkpoints, and still some.
func TestCheckpointsCostAShareOfTheCommitsThatCallThem(t *testing.T) {
	msgs := []fls1.Message{hello(), imageScene(1, sceneHeaderImages)}
	for i := range 6000 {
		seq := uint32(i) + 2 //nolint:gosec // a few
		msgs = append(msgs, fls1.Commit{Seq: seq, Media: float64(seq),
			Ops: []fls1.Op{fls1.PropsOp{ID: 1, Groups: 1 << fls1.GOpacity, Opacity: float32(i%100) / 100}}})
	}
	out, s, end := runScene(t, &tapFeed{frames: framed(t, msgs...)}, nil)
	if !errors.Is(end.err, io.EOF) {
		t.Fatalf("the session ended: %v", end.err)
	}
	in, written := 0, 0
	for i, h := range out.heads {
		switch {
		case h.Tag == "commit":
			in += len(out.bodies[i])
		case h.Checkpoint != nil:
			written += len(out.bodies[i])
		}
	}
	// before the share, every 600 commits called one: 10 checkpoints of the whole scene, about 19x the commits' bytes
	if s.checkpoints == 0 || written > sceneCheckpointShare*in {
		t.Fatalf("%d checkpoints wrote %d bytes for %d bytes of commits (at most %dx)", s.checkpoints, written, in,
			sceneCheckpointShare)
	}
	t.Logf("%d checkpoints, %d bytes for %d bytes of commits", s.checkpoints, written, in)
}
