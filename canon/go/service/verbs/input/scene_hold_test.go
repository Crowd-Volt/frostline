package inputverbs

import (
	"bytes"
	"context"
	"errors"
	"io"
	"testing"
	"time"

	"frostline/domain/fls1"
)

// bigImage is an image past holdFrom whose pixels (and so its hash) depend on k.
func bigImage(k int) fls1.RawImage {
	px := make([]byte, 160*160*4)
	for i := range px {
		px[i] = byte(i*7 + k*13)
	}
	px[0], px[1], px[2] = byte(k), byte(k>>8), byte(k>>16) // unique past 256
	return rawImage(fls1.FormatRGBA8, 160, 160, px)
}

func showOn(seq uint32, id uint64, h fls1.Hash) fls1.Commit {
	return fls1.Commit{Seq: seq, Media: float64(seq), Ops: []fls1.Op{fls1.PropsOp{ID: id, Groups: 1 << fls1.GContents,
		Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: h, W: 160, H: 160, Format: fls1.FormatRGBA8}}}}
}

func nodes(ids ...uint64) fls1.Snapshot {
	ops := make([]fls1.Op, 0, len(ids))
	for _, id := range ids {
		ops = append(ops, fls1.NodeOp{ID: id, Ctx: 1})
	}
	return scene0(1, ops...)
}

// sceneHoldRun plays frames on a clock it moves by step before each one, so the hold sees the device's pace.
func sceneHoldRun(t *testing.T, step time.Duration, msgs ...fls1.Message) (sceneOut, *sceneSession) {
	t.Helper()
	now := time.Unix(1000, 0)
	frames := framed(t, msgs...)
	feed := &tapFeed{frames: frames}
	out, s, end := runScene(t, feed, func(s *sceneSession) {
		s.hold.now = func() time.Time { now = now.Add(step); return now }
	})
	if !errors.Is(end.err, io.EOF) || s.refused != 0 {
		t.Fatalf("ended with %v after %d refusals", end.err, s.refused)
	}
	return out, s
}

func written(out sceneOut) map[string]int {
	at := map[string]int{}
	for i := range out.heads {
		if img := out.heads[i].Img; img != "" {
			at[img] = i
		}
	}
	return at
}

// A layer whose image changes ten times a second is a moving picture: none of its frames is written while it moves, and the
// one it rests on is written once it rests. Another layer's single image is written before the message that shows it.
func TestAMovingLayersImagesAreHeldAndItsLastIsWrittenWhenItRests(t *testing.T) {
	msgs := []fls1.Message{hello(), nodes(1, 2)}
	seq := uint32(1)
	var last fls1.Hash
	for k := range 20 { // 100 ms apart: two steps of the clock per frame (image, commit)
		img := bigImage(k)
		seq++
		msgs = append(msgs, img, showOn(seq, 1, img.Hash))
		last = img.Hash
	}
	other := bigImage(99)
	seq++
	msgs = append(msgs, other, showOn(seq, 2, other.Hash))
	for range 10 { // the screen rests: clocks only
		msgs = append(msgs, fls1.Clock{Media: float64(seq)})
	}
	out, s := sceneHoldRun(t, 50*time.Millisecond, msgs...)
	got := written(out)
	if _, ok := got[last.String()]; !ok {
		t.Fatalf("the image the layer rests on was never written (%d written)", len(got))
	}
	if _, ok := got[other.Hash.String()]; !ok {
		t.Fatal("another layer's image was held")
	}
	if len(got) > 2+holdChanges { // the first few, before it was seen to move, and the last
		t.Fatalf("%d images written of 21: the moving layer's frames went out", len(got))
	}
	if s.hold.bytes != 0 || len(s.hold.waiting) != 0 {
		t.Fatalf("still held: %d bytes, %d waiting", s.hold.bytes, len(s.hold.waiting))
	}
}

// A list that loads: twelve layers each get one new image within a second. None of them moves, so every image is written.
func TestManyLayersEachWithOneNewImageAreAllWritten(t *testing.T) {
	ids := make([]uint64, 12)
	for i := range ids {
		ids[i] = uint64(i) + 1 //nolint:gosec // small
	}
	msgs := []fls1.Message{hello(), nodes(ids...)}
	want := []string{}
	for i, id := range ids {
		img := bigImage(i)
		msgs = append(msgs, img, showOn(uint32(i)+2, id, img.Hash)) //nolint:gosec // small
		want = append(want, img.Hash.String())
	}
	out, _ := sceneHoldRun(t, 10*time.Millisecond, msgs...)
	got := written(out)
	for _, h := range want {
		at, ok := got[h]
		if !ok {
			t.Fatalf("image %s of a list was held", h[:8])
		}
		named := -1 // the commit that shows it comes after it
		for i := at + 1; i < len(out.heads); i++ {
			if out.heads[i].Tag == "commit" {
				named = i
				break
			}
		}
		if named < 0 {
			t.Fatalf("image %s written after the message that names it", h[:8])
		}
	}
}

// An image nothing names is not kept for ever: it is written after holdUnnamed.
func TestAnImageNothingNamesIsWrittenAfterAWhile(t *testing.T) {
	img := bigImage(1)
	msgs := []fls1.Message{hello(), nodes(1), img}
	for i := range 30 {
		msgs = append(msgs, fls1.Clock{Media: float64(i)}, showOn(uint32(i)+2, 1, fls1.Hash{byte(i), 1})) //nolint:gosec // small
	}
	out, _ := sceneHoldRun(t, 100*time.Millisecond, msgs...)
	if _, ok := written(out)[img.Hash.String()]; !ok {
		t.Fatal("an unnamed image was held for ever")
	}
}

// What waits is bounded: past holdMostBytes an image is written at once.
func TestTheHoldIsBounded(t *testing.T) {
	h := newImageHold()
	n := 0
	for k := 0; ; k++ {
		if !h.take(bigImage(k)) {
			break
		}
		n++
		if n > holdMostBytes/(160*160*4)+1 {
			t.Fatalf("held %d images, %d bytes", n, h.bytes)
		}
	}
	if h.bytes > holdMostBytes {
		t.Fatalf("held %d bytes", h.bytes)
	}
}

// Core Animation replaces a layer's render object each time the layer changes, and the tap names nodes by those objects: a
// picture that moves is a new tap node in every commit. The hold still sees one layer that moves (the viewer's id stays).
func TestAMovingLayerIsHeldWhenTheTapRenamesItEachFrame(t *testing.T) {
	msgs := []fls1.Message{hello(), scene0(1, fls1.CtxOp{Ctx: 1, Root: 1}, fls1.NodeOp{ID: 1, Ctx: 1}, fls1.NodeOp{ID: 2, Ctx: 1},
		fls1.KidsOp{ID: 1, Kids: []uint64{2}})}
	seq, was := uint32(1), uint64(2)
	var last fls1.Hash
	for k := range 20 {
		img := bigImage(k)
		seq++
		now := uint64(100 + k) //nolint:gosec // small
		msgs = append(msgs, img, fls1.Commit{Seq: seq, Media: float64(seq), Ops: []fls1.Op{
			fls1.NodeOp{ID: now, Ctx: 1},
			fls1.PropsOp{ID: now, Groups: 1 << fls1.GContents,
				Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: img.Hash, W: 160, H: 160, Format: fls1.FormatRGBA8}},
			fls1.KidsOp{ID: 1, Kids: []uint64{now}},
			fls1.DropOp{ID: was},
		}})
		was, last = now, img.Hash
	}
	for range 20 { // a second of clocks: it rests
		msgs = append(msgs, fls1.Clock{Media: float64(seq)})
	}
	out, s := sceneHoldRun(t, 50*time.Millisecond, msgs...)
	got := written(out)
	if _, ok := got[last.String()]; !ok {
		t.Fatalf("the image the layer rests on was never written (%d written)", len(got))
	}
	if len(got) > 1+holdChanges {
		t.Fatalf("%d images written of 20: the tap's new names hid that the layer moves", len(got))
	}
	if s.hold.bytes != 0 || len(s.hold.waiting) != 0 {
		t.Fatalf("still held: %d bytes, %d waiting", s.hold.bytes, len(s.hold.waiting))
	}
}

// contentsOn is a props op that shows image h on layer id.
func contentsOn(id uint64, h fls1.Hash) fls1.Op {
	return fls1.PropsOp{ID: id, Groups: 1 << fls1.GContents, Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: h, W: 160, H: 160,
		Format: fls1.FormatRGBA8}}
}

// A tap that names a new layer in every commit keeps at most holdMostNodes counts, and each layer at most holdChanges times.
func TestTheHoldCountsAtMostHoldMostNodesLayers(t *testing.T) {
	h := newImageHold()
	for id := range 3 * holdMostNodes {
		h.place([]fls1.Op{contentsOn(uint64(id)+1, fls1.Hash{byte(id), byte(id >> 8)})}) //nolint:gosec // small
		if len(h.layers) > holdMostNodes {
			t.Fatalf("%d layers counted", len(h.layers))
		}
	}
	for k := range 1000 {
		h.place([]fls1.Op{contentsOn(1, fls1.Hash{byte(k), byte(k >> 8), 1})})
	}
	l := h.layers[1]
	if l == nil {
		t.Fatal("layer 1 not counted")
	}
	if n := len(l.changes); n > holdChanges {
		t.Fatalf("one layer keeps %d change times", n)
	}
}

// steppedFeed moves the hold's clock by step before each frame.
type steppedFeed struct {
	*tapFeed
	now  *time.Time
	step time.Duration
}

func (f steppedFeed) Next(ctx context.Context) ([]byte, error) {
	*f.now = f.now.Add(f.step)
	return f.tapFeed.Next(ctx)
}

// On a still screen only CLOCKs come: an image nothing names is written after holdUnnamed all the same, and not before.
func TestAnUnnamedImageIsWrittenOnAStillScreenAfterHoldUnnamed(t *testing.T) {
	img := bigImage(1)
	msgs := []fls1.Message{hello(), nodes(1), img}
	for i := range 30 {
		msgs = append(msgs, fls1.Clock{Media: float64(i)})
	}
	now := time.Unix(1000, 0)
	var buf bytes.Buffer
	s := newSceneSession(&buf, 1)
	s.hold.now = func() time.Time { return now }
	if err := s.run(context.Background(), steppedFeed{&tapFeed{frames: framed(t, msgs...)}, &now, 100 * time.Millisecond}); !errors.Is(err, io.EOF) {
		t.Fatal(err)
	}
	out := readScene(t, buf.Bytes())
	at, ok := written(out)[img.Hash.String()]
	if !ok {
		t.Fatalf("an unnamed image waited 3 s of CLOCKs (%d bytes held)", s.hold.bytes)
	}
	clocks := 0
	for i := range at {
		if out.heads[i].Tag == "clock" {
			clocks++
		}
	}
	if waited := time.Duration(clocks+1) * 100 * time.Millisecond; waited < holdUnnamed || waited > holdUnnamed+200*time.Millisecond {
		t.Fatalf("written after %v, not at holdUnnamed (%v)", waited, holdUnnamed)
	}
}

// A layer that rests on an image it never held: the frame it held before is not written, at rest or at a new SNAPSHOT.
func TestAHeldFrameTheLayerMovedPastIsNeverWritten(t *testing.T) {
	for _, snapshot := range []bool{false, true} {
		msgs := []fls1.Message{hello(), nodes(1)}
		seq := uint32(1)
		var past fls1.Hash
		for k := range 8 {
			img := bigImage(k)
			seq++
			msgs = append(msgs, img, showOn(seq, 1, img.Hash))
			past = img.Hash
		}
		for k := range 30 { // it goes on moving, through images below holdFrom, for 1.2 s
			seq++
			msgs = append(msgs, showOn(seq, 1, fls1.Hash{0xe0, byte(k)}))
		}
		if snapshot {
			seq++
			msgs = append(msgs, hello(), fls1.Snapshot{Seq: seq, Media: 1, DisplayCtx: 1, Ops: []fls1.Op{fls1.NodeOp{ID: 1, Ctx: 1},
				contentsOn(1, fls1.Hash{0xe0, 29})}})
		}
		for range 20 {
			msgs = append(msgs, fls1.Clock{Media: float64(seq)})
		}
		out, s := sceneHoldRun(t, 20*time.Millisecond, msgs...)
		if _, ok := written(out)[past.String()]; ok {
			t.Fatalf("snapshot %v: a frame the layer moved past was written", snapshot)
		}
		if s.hold.bytes != 0 || len(s.hold.waiting) != 0 || len(s.hold.moving) != 0 {
			t.Fatalf("snapshot %v: still held: %d bytes, %d waiting, %d moving", snapshot, s.hold.bytes, len(s.hold.waiting), len(s.hold.moving))
		}
	}
}

// Two layers holding one image: a new SNAPSHOT keeps it waiting once, and counts its bytes once.
func TestASnapshotCountsAnImageTwoLayersHeldOnce(t *testing.T) {
	h := newImageHold()
	now := time.Unix(1000, 0)
	h.now = func() time.Time { return now }
	img := bigImage(1)
	for _, id := range []uint64{1, 2} {
		for k := range holdChanges {
			now = now.Add(10 * time.Millisecond)
			h.place([]fls1.Op{contentsOn(id, fls1.Hash{byte(k), byte(id)})})
		}
		h.take(img)
		h.place([]fls1.Op{contentsOn(id, img.Hash)})
	}
	h.reset()
	if h.bytes != len(img.Pixels) || len(h.waiting) != 1 {
		t.Fatalf("after a SNAPSHOT: %d bytes for %d waiting (one image is %d)", h.bytes, len(h.waiting), len(img.Pixels))
	}
}

// Each scene call has its own hold: an image one call keeps is never written to another's viewer.
func TestEachSceneCallHasItsOwnHold(t *testing.T) {
	img := bigImage(1)
	_, a := sceneHoldRun(t, 10*time.Millisecond, hello(), nodes(1), img) // the call ends with img waiting
	if len(a.hold.waiting) != 1 {
		t.Fatalf("call a holds %d images", len(a.hold.waiting))
	}
	msgs := []fls1.Message{hello(), nodes(1)}
	for i := range 30 {
		msgs = append(msgs, fls1.Clock{Media: float64(i)}, showOn(uint32(i)+2, 1, fls1.Hash{byte(i), 2})) //nolint:gosec // small
	}
	out, b := sceneHoldRun(t, 100*time.Millisecond, msgs...)
	if b.hold == a.hold {
		t.Fatal("two calls share one hold")
	}
	if _, ok := written(out)[img.Hash.String()]; ok {
		t.Fatal("call b wrote an image only call a was sent")
	}
}
