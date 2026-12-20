package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/draw"
	"image/jpeg"
	"strings"
	"testing"
	"time"
)

// A frame's render time is read only as a finite number of seconds above 0 and under mediaMost, written short.
func TestAFramesMediaIsASaneNumberOnly(t *testing.T) {
	for raw, want := range map[string]float64{
		`716.25`: 716.25, `7`: 7, `3.1999e9`: 3.1999e9, `3.2e9`: 0, `1234567.123456`: 1234567.123456,
		``: 0, `"716"`: 0, `"NaN"`: 0, `"Infinity"`: 0, `true`: 0, `null`: 0, `{}`: 0, `[716]`: 0,
		`-1`: 0, `0`: 0, `-0`: 0, `1e400`: 0, `-1e400`: 0, `3.3e9`: 0, `1e300`: 0,
		`716.250000000000000000000000000001`: 0, // past mediaText bytes
	} {
		if got := frameMedia(json.RawMessage(raw)); got != want {
			t.Errorf("media %s read as %v, want %v", raw, got, want)
		}
	}
}

// Whatever a frames record says as its media, the record is read: a value that is no time is dropped, not the picture.
func TestNoMediaStopsTheStream(t *testing.T) {
	for _, raw := range []string{`1e400`, `"NaN"`, `{"a":[1,2]}`, `-5`, strings.Repeat("9", 400)} {
		rec := &record{}
		line := `{"device":"phone","source":"frames","frame":1,"bytes":3,"media":` + raw + "}\n"
		if err := json.Unmarshal([]byte(line), rec); err != nil {
			t.Fatalf("a record with media %s is not read: %v", raw[:min(len(raw), 20)], err)
		}
		if frameMedia(rec.Media) != 0 {
			t.Errorf("media %s taken", raw[:min(len(raw), 20)])
		}
	}
}

// small is a screen of 160 by 96, grey but for a patch of one colour: quick to cut and read, even under -race.
func small(c color.RGBA, patch image.Rectangle) []byte {
	m := image.NewRGBA(image.Rect(0, 0, 160, 96))
	draw.Draw(m, m.Rect, image.NewUniform(color.RGBA{200, 200, 200, 255}), image.Point{}, draw.Src)
	draw.Draw(m, patch, image.NewUniform(c), image.Point{}, draw.Src)
	var out bytes.Buffer
	_ = jpeg.Encode(&out, m, &jpeg.Options{Quality: 90})
	return out.Bytes()
}

// mediaSender is a sender with one device's pictures, nothing beside its stream, and what it wrote to the stream.
func mediaSender() (*sender, *bytes.Buffer) {
	out := &bytes.Buffer{}
	v := &viewer{wake: make(chan struct{}, 1), devices: map[string]*screen{}, sessions: map[string]string{}}
	return &sender{v: v, out: &chunks{w: out}, seen: newReceipts(time.Now())}, out
}

func (w *sender) picture(t *testing.T, body []byte, media string) {
	t.Helper()
	r := &record{Device: "phone", Source: "frames", body: body, at: time.Now()}
	if media != "" {
		r.Media = json.RawMessage(media)
	}
	w.v.put(r)
	if err := w.absorb(); err != nil {
		t.Fatal(err)
	}
}

// part is the next parcel of the device's frame, and the media record it brings, if any.
func (w *sender) part(t *testing.T) (*parcel, map[string]any) {
	t.Helper()
	p := w.gather(room{time.Now(), packetLimit, 1 << 20, 1 << 10}, false)
	if p == nil {
		t.Fatal("no part of a frame")
	}
	line := mediaLine(p)
	if line == nil {
		return p, nil
	}
	var said map[string]any
	if err := json.Unmarshal(line, &said); err != nil || !bytes.HasSuffix(line, []byte("\n")) {
		t.Fatalf("a media record that is none: %q %v", line, err)
	}
	return p, said
}

// rest takes what is left of the frame that goes, and says whether any of it brought a media record.
func (w *sender) rest(t *testing.T) bool {
	t.Helper()
	told := false
	for len(w.devices[0].grid.queue) > 0 {
		_, said := w.part(t)
		told = told || said != nil
	}
	return told
}

// The page is told a frame's render time once, with the frame's first part, as the device's index and the frame's seq: that
// of the picture the frame was cut from, not of a picture that came while its parts went.
func TestAFrameSaysWhenTheDeviceRenderedIt(t *testing.T) {
	w, _ := mediaSender()
	red, blue, green := color.RGBA{200, 30, 30, 255}, color.RGBA{30, 30, 200, 255}, color.RGBA{30, 200, 30, 255}
	w.picture(t, small(red, image.Rect(0, 0, 80, 96)), `716.25`)
	g := w.devices[0].grid
	_, said := w.part(t)
	if want := map[string]any{"source": "media", "index": float64(g.index), "seq": float64(1), "media": 716.25}; fmt.Sprint(said) != fmt.Sprint(want) {
		t.Fatalf("the first frame says %v, want %v", said, want)
	}
	if w.rest(t) {
		t.Fatal("a frame's render time was told twice")
	}
	w.picture(t, small(red, image.Rect(0, 0, 80, 96)), `720`) // the same look: no frame
	if p := w.gather(room{time.Now(), packetLimit, 1 << 20, 1 << 10}, false); p != nil {
		t.Fatalf("a frame for a picture that changed nothing: %+v", p)
	}
	w.picture(t, small(blue, image.Rect(0, 0, 80, 96)), ``) // the canvas server did not say
	if _, said := w.part(t); said != nil || w.rest(t) {
		t.Fatalf("a frame whose picture had no time says %v", said)
	}
	w.picture(t, small(green, image.Rect(0, 0, 80, 96)), `800.5`)
	if _, said := w.part(t); said["seq"] != float64(3) || said["media"] != 800.5 {
		t.Fatalf("frame 3 says %v", said)
	}
	w.picture(t, small(red, image.Rect(0, 0, 80, 96)), `801.5`) // it comes while frame 3's parts go
	if w.rest(t) {
		t.Fatal("frame 3's parts told another time")
	}
	if _, said := w.part(t); said["seq"] != float64(4) || said["media"] != 801.5 {
		t.Fatalf("frame 4 says %v", said)
	}
}

// A render time that is none is dropped; the picture goes as one without.
func TestAFrameWithAnInsaneMediaGoesWithoutIt(t *testing.T) {
	w, _ := mediaSender()
	for i, raw := range []string{`"716"`, `true`, `{}`, `-1`, `0`, `1e400`, `3.3e9`, `716.250000000000000000000000000001`} {
		w.picture(t, small(color.RGBA{uint8(20 * i), 90, 90, 255}, image.Rect(0, 0, 80, 96)), raw) //nolint:gosec // few
		g := w.devices[0].grid
		if g.seq != uint32(i+1) { //nolint:gosec // few
			t.Fatalf("picture %d with media %s is not read", i+1, raw)
		}
		if _, said := w.part(t); said != nil || w.rest(t) {
			t.Fatalf("media %s told as %v", raw, said)
		}
	}
}

// With no connection beside the stream, the record goes over the stream, ahead of the frame's first packet.
func TestOverTheStreamTheMediaRecordGoesAheadOfItsFrame(t *testing.T) {
	w, out := mediaSender()
	w.l = &link{}
	w.picture(t, small(color.RGBA{200, 30, 30, 255}, image.Rect(0, 0, 80, 96)), `716.25`)
	out.Reset()
	if busy, err := w.overStream(time.Now(), 0); err != nil || !busy {
		t.Fatalf("nothing went over the stream: %v", err)
	}
	media := `{"source":"media","index":1,"seq":1,"media":716.25}` + "\n"
	got := out.String()
	if !strings.HasPrefix(got, fmt.Sprintf("%x\r\n%s\r\n", len(media), media)) || !strings.Contains(got, `{"source":"tiles"`) {
		t.Fatalf("over the stream: %.200q", got)
	}
	out.Reset()
	if _, err := w.overStream(time.Now(), 0); err != nil || strings.Contains(out.String(), `"media"`) {
		t.Fatalf("the frame's next part told it again: %.200q %v", out.String(), err)
	}
}

// End to end: a page with connections beside its stream learns, for the frames it shows, when the device rendered them; of
// pictures that said no time, or one that is none, it learns nothing, and shows them all the same.
func TestAPageLearnsWhenTheFramesItShowsWereRendered(t *testing.T) {
	c, _, at := start(t)
	p := open(t, at)
	p.run(true)
	shown := func(what string, col color.RGBA, patch image.Rectangle) uint32 {
		t.Helper()
		eventually(t, what, func() bool { return p.shows(patch.Min.X+5, patch.Min.Y+5, col)() })
		p.mu.Lock()
		defer p.mu.Unlock()
		return p.shown
	}
	want := map[uint32]float64{}
	cases := []struct{ media string }{{`716.25`}, {``}, {`"716"`}, {`1e400`}, {`-1`}, {`3.3e9`}, {`716.250000000000000000000000000001`}, {`720.5`}}
	for i, k := range cases {
		col, patch := color.RGBA{uint8(30 * i), 30, 200, 255}, image.Rect(i*20, 0, i*20+20, 32) //nolint:gosec // few
		c.framed <- framedPicture{media: k.media, body: small(col, patch)}
		seq := shown(fmt.Sprintf("picture %d", i+1), col, patch)
		if v := frameMedia(json.RawMessage(k.media)); v != 0 {
			want[seq] = v
		}
	}
	got := map[uint32]float64{}
	for len(got) < len(want) { // the connection for talk keeps its order: once the last is here, any other would be too
		select {
		case m := <-p.media:
			if m["source"] != "media" || m["index"] != float64(p.index) {
				t.Fatalf("a media record %v", m)
			}
			got[uint32(m["seq"].(float64))] = m["media"].(float64)
		case <-time.After(5 * time.Second):
			t.Fatalf("told %v, want %v", got, want)
		}
	}
	if fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("told %v, want %v", got, want)
	}
}
