package main

import (
	"log"
	"time"
)

// How a device's scene feed (scene.go) rides the edge: its records come from the server beside the pictures, it is one more
// source of the device for the sender, and the page talks back to it. INTERFACE-edge-feed.md, "Wire of the scene feed".
//
// To the page, a scene packet is kindScene, then the packet's number and clock as a picture's, then the device's index, then
// one part. From the page, [kindScene, index, at most hearMost bytes]: anything longer is dropped here, unread.

const (
	kindScene   = 3
	hearMost    = 1 << 10
	sceneQueued = 64 << 20 // a page's scene records the sender has not taken yet; past this, that device's scene ends
)

// sceneSource is a device's feed as the sender schedules it: its parcels carry the device's index, and say they are a scene's.
type sceneSource struct {
	f     *sceneFeed
	g     *grid // the device's pictures: their index is the device's on the page
	ended bool  // put refused a record: the feed said off, and hears nothing more of the server
}

func (s *sceneSource) due(now time.Time) (urgency, time.Duration) {
	if s.g.index == 0 { // the page has no index for the device yet: its grid record goes first
		return beside, never
	}
	return s.f.due(now)
}

func (s *sceneSource) take(r room) *parcel {
	r.limit-- // the index
	p := s.f.take(r)
	if p == nil {
		return nil
	}
	p.body = append([]byte{s.g.index}, p.body...)
	p.kind = kindScene
	p.from = s
	return p
}

// the feed's parcel without the index, as it made it
func (s *sceneSource) own(p *parcel) *parcel {
	q := *p
	q.body = p.body[1:]
	return &q
}

func (s *sceneSource) lost(p *parcel) { s.f.lost(s.own(p)) }
func (s *sceneSource) read(p *parcel) { s.f.read(s.own(p)) }

func (s *sceneSource) put(r *record) {
	if s.ended {
		return
	}
	if err := s.f.put(r); err != nil {
		log.Printf("edge: the scene of %s ends: %v", r.Device, err)
		s.end("error")
	}
}

func (s *sceneSource) end(why string) {
	if !s.ended {
		s.ended = true
		s.f.off(why)
		s.f.ended = true
		s.f.drop()
	}
}

// putScene keeps a scene record for the sender's loop, which alone touches the feed. A device whose records pile up past
// sceneQueued loses its scene; its pictures go on.
func (v *viewer) putScene(r *record) {
	if v.scenes == nil {
		v.scenes = map[string][]*record{}
	}
	if v.sceneBroken[r.Device] {
		return
	}
	n := len(r.line) + len(r.body)
	if v.sceneBytes+n > sceneQueued {
		v.sceneBytes -= v.sceneHeld(r.Device)
		delete(v.scenes, r.Device)
		if v.sceneBroken == nil {
			v.sceneBroken = map[string]bool{}
		}
		v.sceneBroken[r.Device] = true
		return
	}
	v.scenes[r.Device] = append(v.scenes[r.Device], r)
	v.sceneBytes += n
}

func (v *viewer) sceneHeld(name string) (n int) {
	for _, r := range v.scenes[name] {
		n += len(r.line) + len(r.body)
	}
	return n
}

// scenes hands each device's waiting scene records to its feed. A device the page has no picture of yet keeps them.
func (w *sender) scenes() {
	w.v.mu.Lock()
	type batch struct {
		d      *device
		recs   []*record
		broken bool
	}
	var all []batch
	for name, recs := range w.v.scenes {
		d := w.device(name)
		if d == nil {
			continue
		}
		all = append(all, batch{d, recs, false})
		w.v.sceneBytes -= w.v.sceneHeld(name)
		delete(w.v.scenes, name)
	}
	for name := range w.v.sceneBroken {
		if d := w.device(name); d != nil {
			all = append(all, batch{d: d, broken: true})
			delete(w.v.sceneBroken, name)
		}
	}
	w.v.mu.Unlock()
	for _, b := range all {
		s := w.sceneOf(b.d)
		if b.broken {
			s.end("behind")
			continue
		}
		for _, r := range b.recs {
			s.put(r)
		}
	}
}

// sceneOf is the device's feed, made on its first record.
func (w *sender) sceneOf(d *device) *sceneSource {
	if d.scene == nil {
		// a new session on the same name goes on counting: the page opens its stream, and drops the old scene
		f := newSceneFeed(w.streams[d.name])
		f.budget = &w.asks // what the page's asks may restart, across all of this link's feeds
		d.scene = &sceneSource{f: f, g: d.grid}
		d.sources = append([]source{d.scene}, d.sources...)
	}
	return d.scene
}

// heardScene gives what the page said to a device's feed.
func (w *sender) heardScene() {
	for more := true; more; {
		select {
		case raw := <-w.t.sceneHeard:
			for _, d := range w.devices {
				if d.scene != nil && d.grid.index == raw[0] && d.grid.index != 0 {
					d.scene.f.hear(raw[1:])
				}
			}
		default:
			more = false
		}
	}
}

// sceneRecord says whether a record is a scene's, by its source alone.
func sceneRecord(r *record) bool { return r.Source == "scene" }
