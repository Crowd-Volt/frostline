package scenetap

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"time"
)

// The readers' places on the demand page (scene_tap.h): eight of 64 bytes from byte 64 on, each {reader, epoch, position, beat,
// check, form} in little endian 64-bit words. The tap writes an image into the ring only while the readers have little left to read,
// so an app whose images are more than the ring holds no longer makes them fall behind and ask for everything again. Messages
// other than images never wait. A slow reader is waited for when it is alone, and not beside a quick one: then it may fall
// behind (fellBehind), and while it waits to ask for everything again it says no place (moved). A kit from before the places does
// not look at them. A reader that finds all eight taken has none: it may fall behind, as before.
//
// The last word says that the reader knows form 2 of the feed (wordsCheck of {reader, 2}). The tap speaks form 2 while every reader
// on the page does; a kit from before it writes nothing there.
//
// The app can write this page as it can write the rest of it: its places then keep images of its own screen out of its own
// device's stream, or are not looked at. This side compares the words of the others and never uses one.
const (
	places    = 8
	placeAt   = 64
	placeSize = 64

	// placeEvery: how far a reader is goes on the page with each beat, and once it has read this much more
	placeEvery = 1 << 20
	// placeStale: another reader's place whose beat has not moved for so long is free (its process died: Close frees it)
	placeStale = 2 * time.Second

	// slowAfter: a reader that falls behind the ring and had not read everything for so long was slow. It asks for a SNAPSHOT
	// after slowPause, doubled each time it was slow up to slowMost; slowForgiven after the last time it begins anew
	slowAfter    = time.Second
	slowPause    = 2 * time.Second
	slowMost     = 30 * time.Second
	slowForgiven = 2 * time.Minute
)

// place is how far a reader is: it has copied everything before pos out of the ring of that epoch.
type place struct{ epoch, pos uint64 }

// readerID names a reader on the page: random, never 0.
func readerID() uint64 {
	var b [8]byte
	_, _ = rand.Read(b[:]) // crypto/rand's Read never fails
	return binary.LittleEndian.Uint64(b[:]) | 1
}

// neighbours is what a reader last saw in each place, and since when the beat there stands.
type neighbours [places]struct {
	since        time.Time
	reader, beat uint64
}

// say writes into page p that reader id is at at: into the place that has its name, else into a free one, else into one whose
// reader has gone (placeStale). With none, or without an id, the page stays as it is. alone: no other reader is there, or all have gone.
func (n *neighbours) say(p []byte, id uint64, at place, form int, now time.Time) (alone bool) {
	if id == 0 || len(p) < placeAt+places*placeSize {
		return false
	}
	mine, free, gone := -1, -1, -1
	alone = true
	for i := places - 1; i >= 0; i-- { // from the last, so that the first of each kind is found
		w := p[placeAt+i*placeSize:]
		reader, beat := binary.LittleEndian.Uint64(w), binary.LittleEndian.Uint64(w[24:])
		switch {
		case reader == id:
			mine = i
		case reader == 0 || binary.LittleEndian.Uint64(w[32:]) != wordsCheck(reader, binary.LittleEndian.Uint64(w[8:]), binary.LittleEndian.Uint64(w[16:]), beat):
			free = i
		case n[i].since.IsZero() || n[i].reader != reader || n[i].beat != beat:
			n[i].reader, n[i].beat, n[i].since = reader, beat, now
			alone = false
		case now.Sub(n[i].since) >= placeStale:
			gone = i
		default:
			alone = false
		}
	}
	for _, i := range [3]int{mine, free, gone} {
		if i < 0 {
			continue
		}
		w := p[placeAt+i*placeSize:]
		beat := binary.LittleEndian.Uint64(w[24:]) + 1
		knows := uint64(0) // form 1: what a host from before form 2 leaves there never holds for another reader (scene_tap.h)
		if form >= 2 {
			knows = wordsCheck(id, 2)
		}
		for k, v := range [6]uint64{id, at.epoch, at.pos, beat, wordsCheck(id, at.epoch, at.pos, beat), knows} {
			binary.LittleEndian.PutUint64(w[8*k:], v)
		}
		return alone
	}
	return alone
}

// slowness is how often a slow reader has fallen behind the ring lately.
type slowness struct {
	level time.Time     // when it last had read everything there was
	fell  time.Time     // when it last fell behind and was slow
	pause time.Duration // how long it waited then
}

// wait is how long a reader that falls behind now waits before it asks for a SNAPSHOT. That starts every reader of the device
// over, and the images that a quick one beside it still lacks come while it waits. One that was slow this time waits longer than
// the last time. One that was not waits as long as the last time, until slowForgiven: while a slow one waits its viewer's line
// saves up room, so it may read everything after the start and fall behind within the second.
func (l *slowness) wait(now time.Time) time.Duration {
	if now.Sub(l.fell) >= slowForgiven {
		l.pause = 0
	}
	if now.Sub(l.level) >= slowAfter {
		l.fell = now
		l.pause = min(max(2*l.pause, slowPause), slowMost)
	}
	return l.pause
}

// leave frees this reader's place. The page may be gone with its device: then there is nothing to free.
func (s *Stream) leave() {
	if s.id == 0 {
		return
	}
	s.page.Lock()
	defer s.page.Unlock()
	_ = s.frames.EditPage(context.Background(), DemandPage, demandSize, lockWait, false, func(p []byte) {
		for i := range places {
			if w := p[placeAt+i*placeSize:][:placeSize]; binary.LittleEndian.Uint64(w) == s.id {
				clear(w)
			}
		}
	})
}
