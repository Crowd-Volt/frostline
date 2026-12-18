package main

import (
	"bytes"
	"compress/flate"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math/rand"
	"testing"
	"time"
)

// fls1Msg is one FLS1 message: u32 BE length, tag, payload (FLS1.md §2). Snapshots and commits start with u32 LE seq.
func fls1Msg(tag byte, seq uint32, pad int, rnd *rand.Rand) []byte {
	payload := make([]byte, 4+pad)
	binary.LittleEndian.PutUint32(payload, seq)
	for i := 4; i < len(payload); i++ {
		payload[i] = byte(rnd.Intn(8)) // compressible, as real ops are
	}
	m := make([]byte, 5, 5+len(payload))
	binary.BigEndian.PutUint32(m, uint32(1+len(payload)))
	m[4] = tag
	return append(m, payload...)
}

func sceneRec(head map[string]any, body []byte) *record {
	head["device"], head["source"] = "phone", "scene"
	if body != nil {
		head["bytes"] = len(body)
	}
	line, _ := json.Marshal(head)
	return &record{Device: "phone", Source: "scene", line: append(line, '\n'), body: body, at: time.Now()}
}

// pagePlayer is the page's half: it holds parts by stream and offset, inflates in order, and reads the messages.
type pagePlayer struct {
	t       *testing.T
	stream  uint16
	parts   map[int][]byte
	at      int      // stream bytes taken in order
	comp    []byte   // the stream's bytes in order
	done    int      // inflated bytes already split into messages
	seqs    []uint32 // seq of every SNAPSHOT/COMMIT applied on the current stream
	snaps   int
	images  map[[16]byte][]byte
	imParts map[[16]byte]map[int][]byte
	total   map[[16]byte]int
	starts  int
}

func newPage(t *testing.T) *pagePlayer {
	return &pagePlayer{t: t, parts: map[int][]byte{}, images: map[[16]byte][]byte{}, imParts: map[[16]byte]map[int][]byte{},
		total: map[[16]byte]int{}}
}

func (p *pagePlayer) part(b []byte) {
	switch b[0] {
	case partStatus:
		var s struct {
			Stream *uint16 `json:"stream"`
			Off    string  `json:"off"`
		}
		if err := json.Unmarshal(b[1:], &s); err != nil {
			p.t.Fatalf("a status that is none: %v", err)
		}
		if s.Stream != nil && s.Off == "" && *s.Stream > p.stream {
			p.stream, p.parts, p.at, p.comp, p.done, p.seqs = *s.Stream, map[int][]byte{}, 0, nil, 0, nil
			p.starts++
		}
	case partStream:
		n := binary.LittleEndian.Uint16(b[1:])
		off := int(binary.LittleEndian.Uint32(b[3:]))
		if n != p.stream || off < p.at {
			return
		}
		p.parts[off] = append([]byte(nil), b[streamHead:]...)
		for {
			c, ok := p.parts[p.at]
			if !ok {
				break
			}
			delete(p.parts, p.at)
			p.at += len(c)
			p.comp = append(p.comp, c...)
		}
		p.inflate()
	case partImage:
		var h [16]byte
		copy(h[:], b[1:17])
		off := int(binary.LittleEndian.Uint32(b[18:]))
		total := int(binary.LittleEndian.Uint32(b[22:]))
		if p.imParts[h] == nil {
			p.imParts[h] = map[int][]byte{}
		}
		p.imParts[h][off], p.total[h] = append([]byte(nil), b[imageHead:]...), total
		var whole []byte
		for at := 0; at < total; {
			c, ok := p.imParts[h][at]
			if !ok {
				return
			}
			whole, at = append(whole, c...), at+len(c)
		}
		p.images[h] = whole
	}
}

// inflate inflates the stream so far (a browser's DecompressionStream does this as bytes come) and splits the new messages.
func (p *pagePlayer) inflate() {
	all, _ := io.ReadAll(flate.NewReader(bytes.NewReader(p.comp))) // flushed: every whole message is in what it gives
	if len(all) < p.done {
		return
	}
	buf := all[p.done:]
	for len(buf) >= 5 {
		size := int(binary.BigEndian.Uint32(buf))
		if len(buf) < 4+size {
			break
		}
		m := buf[:4+size]
		buf = buf[4+size:]
		p.done += 4 + size
		switch m[4] {
		case 0x11:
			p.snaps++
			p.seqs = []uint32{binary.LittleEndian.Uint32(m[5:])}
		case 0x12:
			seq := binary.LittleEndian.Uint32(m[5:])
			if len(p.seqs) == 0 {
				p.t.Fatalf("stream %d: a COMMIT %d before any SNAPSHOT", p.stream, seq)
			}
			if last := p.seqs[len(p.seqs)-1]; seq != last+1 {
				p.t.Fatalf("stream %d: COMMIT %d after %d", p.stream, seq, last)
			}
			p.seqs = append(p.seqs, seq)
		}
	}
}

func (p *pagePlayer) says() []byte {
	b, _ := json.Marshal(map[string]any{"read": []int{int(p.stream), p.at}})
	return b
}

// drive sends what the feed has, losing some parcels and answering the rest, the way the sender and the page do.
func drive(f *sceneFeed, p *pagePlayer, rnd *rand.Rand, loss float64, limit int) (sent int) {
	var late []*parcel
	for range 100000 {
		if _, in := f.due(time.Now()); in != 0 {
			break
		}
		pc := f.take(room{now: time.Now(), limit: limit, budget: 1 << 20})
		if pc == nil {
			break
		}
		sent += len(pc.body)
		if len(pc.body)+packetHead > limit {
			p.t.Fatalf("a parcel of %d bytes over a limit of %d", len(pc.body)+packetHead, limit)
		}
		switch r := rnd.Float64(); {
		case r < loss:
			f.lost(pc)
		case r < loss*2: // comes late, after what was sent after it
			late = append(late, pc)
		default:
			p.part(pc.body)
			f.read(pc)
		}
		if rnd.Intn(8) == 0 {
			f.hear(p.says())
		}
	}
	for _, pc := range late {
		p.part(pc.body)
		f.read(pc)
	}
	f.hear(p.says())
	return sent
}

// A real-shaped scene over a lossy, reordering link: every stream the page starts is a SNAPSHOT and then each COMMIT in turn,
// no gap, and the page ends at the newest seq with every image whole.
func TestSceneFeedLossAndOrder(t *testing.T) {
	for _, loss := range []float64{0, 0.04, 0.2} {
		t.Run(fmt.Sprintf("loss%.2f", loss), func(t *testing.T) {
			rnd := rand.New(rand.NewSource(7))
			f, p := newSceneFeed(0), newPage(t)
			put := func(r *record) {
				if err := f.put(r); err != nil {
					t.Fatal(err)
				}
			}
			put(sceneRec(map[string]any{"scene": 1, "w": 402, "h": 874}, nil))
			put(sceneRec(map[string]any{"fls1": 1, "tag": "hello"}, fls1Msg(0x10, 0, 30, rnd)))
			pngs := map[[16]byte][]byte{}
			addImage := func() string {
				png := make([]byte, 1000+rnd.Intn(40000))
				_, _ = rnd.Read(png)
				var h [16]byte
				_, _ = rnd.Read(h[:])
				pngs[h] = png
				name := hex.EncodeToString(h[:])
				put(sceneRec(map[string]any{"img": name, "format": 0, "w": 10, "h": 10, "type": "image/png"}, png))
				return name
			}
			names := []string{addImage(), addImage()}
			put(sceneRec(map[string]any{"fls1": 2, "tag": "snapshot", "seq": 1, "images": names}, fls1Msg(0x11, 1, 20000, rnd)))
			seq := uint32(1)
			for range 400 {
				if rnd.Intn(20) == 0 {
					addImage()
				}
				seq++
				put(sceneRec(map[string]any{"fls1": seq + 1, "tag": "commit", "seq": seq}, fls1Msg(0x12, seq, rnd.Intn(3000), rnd)))
				drive(f, p, rnd, loss, 1200)
			}
			for range 50 {
				drive(f, p, rnd, 0, 1200)
			}
			if p.starts == 0 || p.snaps == 0 {
				t.Fatalf("the page never started a stream: starts %d snapshots %d", p.starts, p.snaps)
			}
			if got := p.seqs[len(p.seqs)-1]; got != seq {
				t.Fatalf("the page ends at seq %d, the scene at %d", got, seq)
			}
			for h, png := range pngs {
				if !bytes.Equal(p.images[h], png) {
					t.Fatalf("image %x: %d of %d bytes whole", h[:4], len(p.images[h]), len(png))
				}
			}
			t.Logf("loss %.2f: %d streams, held %d bytes", loss, p.starts, f.holds())
		})
	}
}

// A page that never answers: the stream does not grow without end, a fresh one starts from the newest base instead.
func TestSceneFeedRestartsWhenThePageFallsFarBehind(t *testing.T) {
	rnd := rand.New(rand.NewSource(3))
	f := newSceneFeed(0)
	_ = f.put(sceneRec(map[string]any{"scene": 1, "w": 402, "h": 874}, nil))
	_ = f.put(sceneRec(map[string]any{"fls1": 1, "tag": "hello"}, fls1Msg(0x10, 0, 30, rnd)))
	_ = f.put(sceneRec(map[string]any{"fls1": 2, "tag": "snapshot", "seq": 1}, fls1Msg(0x11, 1, 5000, rnd)))
	take := func() {
		for f.take(room{now: time.Now(), limit: 1200}) != nil {
		}
	}
	take()
	first := f.stream
	for seq := uint32(2); seq < 3000; seq++ {
		noise := make([]byte, 400) // little to compress: the stream grows fast
		_, _ = rnd.Read(noise)
		m := fls1Msg(0x12, seq, 0, rnd)
		binary.BigEndian.PutUint32(m, uint32(1+4+len(noise)))
		_ = f.put(sceneRec(map[string]any{"tag": "commit", "seq": seq}, append(m, noise...)))
		take()
	}
	if f.stream == first {
		t.Fatalf("a page that never read kept one stream of %d bytes", f.outAt+len(f.out))
	}
	if n := len(f.out); n > f.startAt+unanswered+64<<10 {
		t.Fatalf("held %d stream bytes for a page that reads nothing", n)
	}
}

// What a page says is not trusted: junk, other streams, offsets past what went and keys the edge does not read change nothing they should not.
func TestSceneFeedHearsNothingItShouldNot(t *testing.T) {
	rnd := rand.New(rand.NewSource(5))
	f := newSceneFeed(0)
	_ = f.put(sceneRec(map[string]any{"scene": 1, "w": 402, "h": 874}, nil))
	_ = f.put(sceneRec(map[string]any{"tag": "hello"}, fls1Msg(0x10, 0, 30, rnd)))
	_ = f.put(sceneRec(map[string]any{"tag": "snapshot", "seq": 1}, fls1Msg(0x11, 1, 5000, rnd)))
	for f.take(room{now: time.Now(), limit: 1200}) != nil {
	}
	for _, junk := range []string{``, `{`, `[]`, `{"read":[1]}`, `{"read":[1,99999999]}`, `{"read":[7,10]}`, `{"read":[1,-5]}`,
		`{"again":9}`, `{"drawn":7}`, `{"covers":"yes"}`, `{"need":["zz"]}` /* a key the edge no longer reads */} {
		f.hear([]byte(junk))
	}
	if f.applied > f.sent {
		t.Fatalf("the page said it applied %d of %d sent", f.applied, f.sent)
	}
	f.due(time.Now()) // only due restarts: an ask for another stream (again 9) must not have been taken
	if f.stream != 1 || f.fresh || f.againAsked {
		t.Fatalf("junk restarted the stream: stream %d fresh %v asked %v", f.stream, f.fresh, f.againAsked)
	}
	if f.drawn != 0 || f.covers() {
		t.Fatal("junk changed coverage")
	}
	f.hear([]byte(`{"covers":true,"drawn":0.9,"stream":1}`))
	if !f.covers() || f.drawn != 0.9 {
		t.Fatal("a page's covers was not heard")
	}
	f.hear([]byte(`{"again":1}`))
	f.due(time.Now()) // the first ask restarts at once; another waits for againFloor
	if !f.fresh {
		t.Fatal("again for the page's stream did not restart it")
	}
	f.take(room{now: time.Now(), limit: 1200}) // stream 2 starts
	f.take(room{now: time.Now(), limit: 1200})
	f.hear([]byte(`{"read":[1,600]}`)) // an old stream's read says nothing of this one
	if f.stream != 2 || f.applied != 0 {
		t.Fatalf("stream %d: an old stream's read moved applied to %d", f.stream, f.applied)
	}
	if err := f.put(sceneRec(map[string]any{"img": "nothex"}, []byte{1})); err == nil {
		t.Fatal("an image with a bad name was taken")
	}
	if err := f.put(sceneRec(map[string]any{"scene": 1, "w": -1, "h": 2}, nil)); err == nil {
		t.Fatal("a display of negative size was taken")
	}
}
