package main

import (
	"bytes"
	"crypto/md5" //nolint:gosec // the verb names images by md5 of the pixels; here only to make names
	"encoding/hex"
	"fmt"
	"image"
	"image/png"
	"math/rand"
	"testing"
	"time"
)

func secNoisePNG(t *testing.T, seed int64) []byte {
	t.Helper()
	r := rand.New(rand.NewSource(seed)) //nolint:gosec // test noise
	m := image.NewRGBA(image.Rect(0, 0, 160, 160))
	_, _ = r.Read(m.Pix)
	for i := 3; i < len(m.Pix); i += 4 {
		m.Pix[i] = 255
	}
	var b bytes.Buffer
	if err := png.Encode(&b, m); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func secImg(f *sceneFeed, body []byte) error {
	sum := md5.Sum(body) //nolint:gosec // a name, not a check
	line := fmt.Sprintf(`{"img":%q,"bytes":%d}`, hex.EncodeToString(sum[:]), len(body))
	return f.put(&record{line: []byte(line), body: body})
}

// SEC-3337 M1: a feed that is dropped (forget on a session end, page gone) while many reductions finish must not keep the
// global reduce slots: another feed's photos are still made smaller.
func TestSEC3337ReduceSlotsWedge(t *testing.T) {
	a := newSceneFeed(0)
	for i := range 70 {
		p := secNoisePNG(t, int64(i))
		if !wantsReduce(p) {
			t.Fatalf("image %d (%d bytes) not reduced", i, len(p))
		}
		if err := secImg(a, p); err != nil {
			t.Fatal(err)
		}
	}
	if a.pending > reducePending {
		t.Fatalf("%d reductions started at once, past %d", a.pending, reducePending)
	}
	// feed a is now dropped: nobody calls a.collect() again
	time.Sleep(3 * time.Second)
	b := newSceneFeed(0)
	if err := secImg(b, secNoisePNG(t, 999)); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		b.collect()
		for _, im := range b.images {
			if !im.busy {
				return
			}
		}
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatalf("feed b's image still busy after 5 s: reduce slots wedged by a dropped feed (len(a.reduced)=%d)", len(a.reduced))
}

// secStart gives a feed a display, HELLO and a SNAPSHOT, and takes its first part: its stream has begun.
func secStart(t *testing.T, f *sceneFeed) {
	t.Helper()
	for _, r := range []struct {
		line string
		body []byte
	}{{`{"scene":1,"w":402,"h":874}`, nil}, {`{"fls1":1,"tag":"hello"}`, []byte{0, 0, 0, 1, 0x10}},
		{`{"fls1":2,"tag":"snapshot","images":[]}`, []byte{0, 0, 0, 1, 0x11}}} {
		if err := f.put(&record{line: []byte(r.line), body: r.body}); err != nil {
			t.Fatal(err)
		}
	}
	if p := f.take(room{limit: 1200}); p == nil {
		t.Fatal("no first part")
	}
}

// SEC-3337 M2: a page still on an older feed's stream says covers with no stream, or with its own: neither rests the new
// session's pictures. Covers for the feed's own stream does.
func TestSEC3337NewSessionFeedCovers(t *testing.T) {
	f := newSceneFeed(0)
	secStart(t, f)
	f.hear([]byte(`{"covers":true,"drawn":1}`))
	if f.covers() {
		t.Fatalf("stream %d covered by a page that named no stream", f.stream)
	}
	f.hear([]byte(`{"covers":true,"drawn":1,"stream":3}`))
	if f.covers() {
		t.Fatalf("stream %d covered by a page on stream 3", f.stream)
	}
	f.hear([]byte(fmt.Sprintf(`{"covers":true,"drawn":1,"stream":%d}`, f.stream)))
	if !f.covers() {
		t.Fatal("the page's covers for this stream was not heard")
	}
}

// SEC-3337 M2: a feed made after a name's earlier session counts on from that session's last stream.
func TestSEC3337AFeedCountsOnFromItsStart(t *testing.T) {
	f := newSceneFeed(5)
	secStart(t, f)
	if f.stream != 6 {
		t.Fatalf("a feed after stream 5 opened stream %d", f.stream)
	}
}

// SEC-3337 L2: what a feed keeps is counted as it comes and goes, and past feedHolds the feed ends: the page keeps its
// pictures.
func TestSEC3337AFeedsMemoryIsCapped(t *testing.T) {
	f := newSceneFeed(0)
	secStart(t, f)
	body := bytes.Repeat([]byte{7}, 8<<20)
	for i := 0; i < feedHolds/len(body)+2 && !f.ended; i++ {
		body[0], body[1] = byte(i), byte(i>>8)
		if err := secImg(f, body); err != nil {
			t.Fatal(err)
		}
		f.collect()
	}
	if !f.ended {
		t.Fatalf("the feed holds %d bytes and goes on", f.holds())
	}
	f2 := newSceneFeed(0)
	secStart(t, f2)
	a, b := secNoisePNG(t, 1)[:1000], secNoisePNG(t, 2)[:2000]
	_ = secImg(f2, a)
	_ = secImg(f2, b)
	f2.keep(nil)
	if got := f2.imageBytes; got != 0 {
		t.Fatalf("images all freed, %d bytes still counted", got)
	}
}

// SEC-3337 L3: a page that asks for its stream again and again restarts it at most once in againFloor.
func TestSEC3337AgainRestartsAtMostOncePerFloor(t *testing.T) {
	f := newSceneFeed(0)
	secStart(t, f)
	now := time.Unix(1000, 0)
	ask := func() { f.hear([]byte(fmt.Sprintf(`{"again":%d}`, f.stream))) }
	streams := func() uint16 {
		f.due(now)
		if f.ready() {
			f.take(room{limit: 1200})
		}
		return f.stream
	}
	ask()
	first := streams()
	for range 20 {
		ask()
		now = now.Add(10 * time.Millisecond)
		streams()
	}
	if f.stream > first+1 {
		t.Fatalf("20 asks in 200 ms restarted the stream %d times", f.stream-first)
	}
	now = now.Add(againFloor)
	if streams() == first {
		t.Fatal("a waiting ask was never answered")
	}
}

// N1: photos waiting to be made smaller that the scene stops naming are let go at once, so the cap sees all a feed keeps.
func TestSEC3337DroppedPhotosLeaveTheReduceQueue(t *testing.T) {
	for range reducers { // every reducer busy with other feeds' photos: this feed's turns stay taken
		reduceSlots <- struct{}{}
	}
	defer func() {
		for range reducers {
			<-reduceSlots
		}
	}()
	f := newSceneFeed(0)
	secStart(t, f)
	base := secNoisePNG(t, 1)
	for i := range 40 {
		body := append(append([]byte{}, base...), byte(i), byte(i>>8)) // a tail after IEND: another name, the same photo
		if err := secImg(f, body); err != nil {
			t.Fatal(err)
		}
		f.keep(nil) // the scene no longer names it
		f.collect()
	}
	queued := 0
	for _, im := range f.toReduce {
		queued += len(im.png)
	}
	if queued != 0 || f.holds() != len(f.hello)+len(f.base)+len(f.out)+f.logBytes+statusBytes(f) {
		t.Fatalf("%d photos (%d bytes) wait that the scene no longer names; holds %d", len(f.toReduce), queued, f.holds())
	}
}

func statusBytes(f *sceneFeed) (n int) {
	for _, s := range f.status {
		n += len(s)
	}
	return n
}

// N2: a feed that ends on "too much" lets go of what it held, and still says why.
func TestSEC3337AnEndedFeedLetsGo(t *testing.T) {
	f := newSceneFeed(0)
	secStart(t, f)
	body := bytes.Repeat([]byte{7}, 8<<20)
	for i := 0; i < feedHolds/len(body)+2 && !f.ended; i++ {
		body[0], body[1] = byte(i), byte(i>>8)
		_ = secImg(f, append([]byte{}, body...))
	}
	if !f.ended {
		t.Fatal("the feed went past its cap")
	}
	if f.holds() != statusBytes(f) || len(f.images) != 0 || len(f.toReduce) != 0 {
		t.Fatalf("ended, it still holds %d bytes, %d images", f.holds(), len(f.images))
	}
	said := false
	for _, s := range f.status {
		said = said || bytes.Contains(s, []byte(`"too much"`))
	}
	if !said {
		t.Fatal("the page is not told the scene ended")
	}
}
