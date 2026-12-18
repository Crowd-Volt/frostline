package main

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"io"
	"math/rand"
	"os"
	"testing"
	"time"
)

// TestSceneReplay plays a recording of live.py's scene records through the feed, as the page would get it, and writes the parts
// for a page's own tests: SCENE_REPLAY=recording.recs SCENE_PARTS_OUT=parts.bin go test -run TestSceneReplay. A recording is
// lines {"t":unix s,"src":"scene"|...,"n":line bytes,"b":body bytes}, each followed by the record's line and body. The parts
// file is, per part: u32 LE milliseconds from the first record, u32 LE length, the kind-3 body. Without SCENE_REPLAY it skips.
func TestSceneReplay(t *testing.T) {
	path := os.Getenv("SCENE_REPLAY")
	if path == "" {
		t.Skip("SCENE_REPLAY names no recording")
	}
	in, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = in.Close() }() // read only
	out := io.Writer(io.Discard)
	if name := os.Getenv("SCENE_PARTS_OUT"); name != "" {
		o, err := os.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		bo := bufio.NewWriter(o)
		t.Cleanup(func() {
			if err := bo.Flush(); err != nil {
				t.Error(err)
			}
			if err := o.Close(); err != nil {
				t.Error(err)
			}
		})
		out = bo
	}
	r := bufio.NewReaderSize(in, 1<<20)
	f, p := newSceneFeed(0), newPage(t)
	rnd := rand.New(rand.NewSource(1))
	var first, last float64
	parts, bytes, images, stream := 0, 0, 0, 0
	for {
		wrap, err := r.ReadBytes('\n')
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		var w struct {
			T   float64 `json:"t"`
			Src string  `json:"src"`
			N   int     `json:"n"`
			B   int     `json:"b"`
		}
		if err := json.Unmarshal(wrap, &w); err != nil {
			t.Fatalf("a wrapper that is none: %v", err)
		}
		line, body := make([]byte, w.N), make([]byte, w.B)
		if _, err := io.ReadFull(r, line); err != nil {
			t.Fatal(err)
		}
		if _, err := io.ReadFull(r, body); err != nil {
			t.Fatal(err)
		}
		if w.Src != "scene" {
			continue
		}
		if first == 0 {
			first = w.T
		}
		last = w.T
		at := time.Unix(0, int64(w.T*1e9))
		rec := &record{line: line, body: body, at: at}
		if w.B == 0 {
			rec.body = nil
		}
		if err := f.put(rec); err != nil {
			t.Fatal(err)
		}
		ms := uint32((w.T - first) * 1000)
		f.due(at)
		for {
			pc := f.take(room{now: time.Now(), limit: 1200, budget: 1 << 20})
			if pc == nil {
				break
			}
			var head [8]byte
			binary.LittleEndian.PutUint32(head[:], ms)
			binary.LittleEndian.PutUint32(head[4:], uint32(len(pc.body)))
			_, _ = out.Write(head[:])
			_, _ = out.Write(pc.body)
			parts++
			bytes += len(pc.body) + packetHead
			switch pc.body[0] {
			case partImage:
				images += len(pc.body) + packetHead
			case partStream:
				stream += len(pc.body) + packetHead
			}
			p.part(pc.body)
			f.read(pc)
			if rnd.Intn(4) == 0 {
				f.hear(p.says())
			}
		}
	}
	for deadline := time.Now().Add(time.Minute); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		busy := false
		for _, im := range f.images {
			busy = busy || im.busy
		}
		pc := f.take(room{now: time.Now(), limit: 1200, budget: 1 << 20})
		for ; pc != nil; pc = f.take(room{now: time.Now(), limit: 1200, budget: 1 << 20}) {
			var head [8]byte
			binary.LittleEndian.PutUint32(head[:], uint32((last-first)*1000))
			binary.LittleEndian.PutUint32(head[4:], uint32(len(pc.body)))
			_, _ = out.Write(head[:])
			_, _ = out.Write(pc.body)
			parts++
			bytes += len(pc.body) + packetHead
			if pc.body[0] == partImage {
				images += len(pc.body) + packetHead
			}
			p.part(pc.body)
			f.read(pc)
		}
		f.due(time.Unix(0, int64((last+2)*1e9)))
		if f.collect(); !busy {
			break
		}
	}
	secs := last - first
	t.Logf("reducing photos took %v of work (%.1f%% of one core over the recording)", f.reducing, f.reducing.Seconds()/max(last-first, 0.001)*100)
	t.Logf("%s: %.1f s, %d parts, %d KB (stream %d KB, images %d KB), %.1f KB/s, %d streams, page at seq %v",
		path, secs, parts, bytes>>10, stream>>10, images>>10, float64(bytes)/1024/max(secs, 0.001), p.starts, tail(p.seqs))
}

func tail(s []uint32) any {
	if len(s) == 0 {
		return "none"
	}
	return s[len(s)-1]
}
