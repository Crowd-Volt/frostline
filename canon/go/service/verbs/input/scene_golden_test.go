package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/fls1"
)

// sceneGoldenPath is the verb's output live.py's tests replay as `frostline scene` (review/tests/test_live.py).
const sceneGoldenPath = "../../../../../review/tests/testdata/scene-verb.rec"

// TestTheRelaysGoldenIsWhatTheVerbWrites: live.py's tests replay review/tests/testdata/scene-verb.rec as this verb's stdout,
// so a relay is tested against the records the verb writes, not a hand-written copy that can drift from them (SEC re-check
// N2: the copy said HELLO and SNAPSHOT, the verb says hello and snapshot). The session runs over a fixed tap: images, a
// scene, commits and checkpoints, a refusal and the scene after it. When the verb's output changes, this fails until the
// golden is written again: FROSTLINE_SCENE_GOLDEN=1 go test ./service/verbs/input -run TestTheRelaysGolden.
func TestTheRelaysGoldenIsWhatTheVerbWrites(t *testing.T) {
	rgba := rawImage(fls1.FormatRGBA8, 2, 1, []byte{100, 50, 0, 200, 0, 0, 0, 0})
	mask := rawImage(fls1.FormatA8, 2, 2, []byte{0, 128, 255, 64})
	forged := rawImage(fls1.FormatA8, 1, 1, []byte{7})
	forged.Pixels = []byte{8}
	shows := func(id uint64, img fls1.RawImage) []fls1.Op {
		return []fls1.Op{fls1.NodeOp{ID: id, Ctx: 1}, fls1.PropsOp{ID: id, Groups: 1 << fls1.GContents,
			Contents: fls1.Contents{Kind: fls1.ContentsImage, Hash: img.Hash, W: img.W, H: img.H, Format: img.Format}}}
	}
	fade := func(seq uint32, op float32) fls1.Commit {
		return fls1.Commit{Seq: seq, Media: float64(seq), Ops: []fls1.Op{fls1.PropsOp{ID: 1, Groups: 1 << fls1.GOpacity, Opacity: op}}}
	}
	msgs := []fls1.Message{hello(), rgba, mask, scene0(1, append(shows(1, rgba), shows(2, mask)...)...),
		fade(2, 0.5), fade(3, 0.25), fls1.Commit{Seq: 4, Media: 4, Ops: []fls1.Op{fls1.DropOp{ID: 2}}}, fade(5, 1), forged,
		hello(), scene0(10, shows(1, rgba)...), fade(11, 0.5), fade(12, 0.75)}
	var out bytes.Buffer
	s := newSceneSession(&out, 1)
	s.checkpointMin, s.checkpointCommits = 1, 2
	one := 1
	if err := s.write(&sceneRecord{Scene: &one, Device: "alpha", W: 402, H: 874}, nil); err != nil {
		t.Fatal(err)
	}
	if err := s.run(context.Background(), &tapFeed{frames: framed(t, msgs...)}); !errors.Is(err, io.EOF) {
		t.Fatalf("the session ended: %v", err)
	}
	body := &sceneReply{OK: true, Messages: s.messages, Images: s.images, Checkpoints: s.checkpoints, Refused: s.refused,
		Ended: "the caller went"}
	body.end(&footer{Command: "scene"})
	reply, err := json.Marshal(body)
	if err != nil {
		t.Fatal(err)
	}
	out.Write(append(reply, '\n'))
	if s.checkpoints == 0 || s.refused != 1 || s.images != 2 {
		t.Fatalf("the golden needs a checkpoint, a refusal and images: %d, %d, %d", s.checkpoints, s.refused, s.images)
	}
	if os.Getenv("FROSTLINE_SCENE_GOLDEN") == "1" {
		if werr := os.WriteFile(filepath.FromSlash(sceneGoldenPath), out.Bytes(), 0o644); werr != nil { //nolint:gosec // a test file in the repo
			t.Fatal(werr)
		}
	}
	want, err := os.ReadFile(filepath.FromSlash(sceneGoldenPath)) //nolint:gosec // the repo's own golden
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(out.Bytes(), want) {
		t.Fatalf("the verb's output changed (%d bytes, the golden %d): rewrite the golden with -scene-golden and check "+
			"review/tests/test_live.py against it", out.Len(), len(want))
	}
}
