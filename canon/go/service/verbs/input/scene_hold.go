package inputverbs

import (
	"time"

	"frostline/domain/fls1"
)

// A layer whose image changes several times a second is a moving picture: an animated illustration, a GIF played by
// swapping contents. Sent as it comes it is video as PNGs: on the Wikipedia feed one 400x400 illustration changed 10 times a
// second, 80 KB a frame, 4.5 MB of the 4.7 MB a page was sent in 40 s (MEASURED, lab 8, 12-17). So a large image waits for
// the first message that names it. If that message shows it on a layer that moves, it is held: the viewer lacks the image
// and cuts that layer from the device's frames, as it does a moving surface. Once the layer rests the newest image is written.
// An image no message names within holdUnnamed is written as before. The PNG of a held frame is never made.
const (
	holdFrom      = 64 << 10 // pixel bytes (128x128 RGBA) from which an image waits for the message that names it
	holdChanges   = 4        // image changes of one layer within holdWithin: it moves
	holdWithin    = time.Second
	holdRest      = 600 * time.Millisecond // no change for this long: it rests, and its newest image is written
	holdUnnamed   = time.Second            // an image waiting this long that nothing named is written anyway
	holdMostBytes = 32 << 20               // pixel bytes waiting or held, all together; past it an image is written at once
	holdMostNodes = 4096                   // layers whose changes are counted; past it the counts start again
)

type heldImage struct {
	at  time.Time
	img fls1.RawImage
}

type layerMotion struct {
	held    *heldImage // the newest image of a moving layer, not written
	changes []time.Time
	last    fls1.Hash
}

type imageHold struct {
	waiting map[fls1.Hash]*heldImage
	layers  map[uint64]*layerMotion
	moving  map[uint64]*layerMotion // the layers whose held is set: rested looks only at these
	now     func() time.Time
	bytes   int
	from    int // holdFrom; in form 2 every image waits for the message it follows
	held    int // images never written because their layer moved on (for the reply and the tests)
}

func newImageHold() *imageHold {
	return &imageHold{waiting: map[fls1.Hash]*heldImage{}, layers: map[uint64]*layerMotion{}, moving: map[uint64]*layerMotion{},
		now: time.Now, from: holdFrom}
}

// take says whether a checked image waits (true) or is written at once (false).
func (h *imageHold) take(m fls1.RawImage) bool {
	n := len(m.Pixels)
	if n < h.from || h.bytes+pictureCost(n) > holdMostBytes {
		return false
	}
	if _, ok := h.waiting[m.Hash]; ok {
		return true
	}
	h.waiting[m.Hash] = &heldImage{img: m, at: h.now()}
	h.bytes += pictureCost(n)
	return true
}

// place goes through the image-contents of a message about to be written. It returns the images to write with the
// message: those it names on a layer that does not move, or that a layer waits for, and those that waited too long unnamed.
func (h *imageHold) place(ops []fls1.Op) (write []fls1.RawImage) {
	now := h.now()
	for _, op := range ops {
		p, ok := op.(fls1.PropsOp)
		if ok && p.Has(fls1.GWaits) && p.Waits.Kind == fls1.ContentsImage {
			if w := h.waiting[p.Waits.Hash]; w != nil {
				delete(h.waiting, p.Waits.Hash)
				h.bytes -= pictureCost(len(w.img.Pixels))
				write = append(write, w.img)
			}
		}
		if !ok || !p.Has(fls1.GContents) || p.Contents.Kind != fls1.ContentsImage {
			continue
		}
		l := h.layer(p.ID)
		if l.last != p.Contents.Hash {
			l.last = p.Contents.Hash
			if len(l.changes) == holdChanges { // only the newest holdChanges times decide whether it moves
				l.changes = append(l.changes[:0], l.changes[1:]...)
			}
			l.changes = append(l.changes, now)
		}
		for len(l.changes) > 0 && now.Sub(l.changes[0]) > holdWithin {
			l.changes = l.changes[1:]
		}
		w, ok := h.waiting[p.Contents.Hash]
		if !ok {
			continue
		}
		delete(h.waiting, p.Contents.Hash)
		if len(l.changes) >= holdChanges { // it moves: keep only its newest, and write none
			if l.held != nil {
				h.bytes -= pictureCost(len(l.held.img.Pixels))
				h.held++
			}
			l.held = w
			h.moving[p.ID] = l
			continue
		}
		h.bytes -= pictureCost(len(w.img.Pixels))
		write = append(write, w.img)
	}
	for hash, w := range h.waiting {
		if now.Sub(w.at) >= holdUnnamed {
			delete(h.waiting, hash)
			h.bytes -= pictureCost(len(w.img.Pixels))
			write = append(write, w.img)
		}
	}
	return write
}

// rested gives the newest image of each layer that stopped moving, to write now.
func (h *imageHold) rested() (write []fls1.RawImage) {
	now := h.now()
	for id, l := range h.moving {
		if l.held == nil || len(l.changes) > 0 && now.Sub(l.changes[len(l.changes)-1]) < holdRest {
			continue
		}
		h.bytes -= pictureCost(len(l.held.img.Pixels))
		if l.held.img.Hash == l.last { // what the layer shows now; an older one is not wanted any more
			write = append(write, l.held.img)
		} else {
			h.held++
		}
		l.held = nil
		delete(h.moving, id)
		delete(h.layers, id)
	}
	return write
}

func (h *imageHold) layer(id uint64) *layerMotion {
	l := h.layers[id]
	if l == nil {
		if len(h.layers) >= holdMostNodes {
			for k, v := range h.layers {
				if v.held == nil {
					delete(h.layers, k)
				}
			}
		}
		l = &layerMotion{}
		h.layers[id] = l
	}
	return l
}

// reset forgets the counts (a new SNAPSHOT from the tap renumbers its layers). A held image its layer still shows waits again,
// by hash, once; one the layer moved past is dropped, as rested drops it.
func (h *imageHold) reset() {
	for _, l := range h.moving {
		_, dup := h.waiting[l.held.img.Hash]
		if dup || l.held.img.Hash != l.last {
			h.bytes -= pictureCost(len(l.held.img.Pixels))
			h.held++
			continue
		}
		h.waiting[l.held.img.Hash] = l.held
	}
	h.layers = map[uint64]*layerMotion{}
	h.moving = map[uint64]*layerMotion{}
}
