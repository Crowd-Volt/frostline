package main

import (
	"encoding/json"
	"math"
	"strconv"
)

// When the device rendered a picture: the canvas server's frames record says it as `media`, in seconds of the host's
// monotonic clock, which is the scene's media clock too. While the page cuts parts of its drawn scene from the device's
// picture, it draws the rest of the scene at that picture's moment, or a scroll shows rows twice. The page learns it per
// frame, as a record of its own beside the frame's packets:
//
//	{"source":"media","index":<the device's index>,"seq":<the frame's seq>,"media":<seconds>}
//
// over the connection for talk as [kindMedia, that line], or over the stream as that record (no bytes follow it) while no
// connection beside the stream is up. It goes once per frame, when the frame's first packet goes. A frame without one, or
// one whose record did not come, is drawn as before: the scene keeps its own clock.

const (
	kindMedia = 4
	// mediaMost is a century of uptime, the bound the canvas server and the page put on it too: from it on a value is no
	// uptime. Under it a double still tells microseconds apart.
	mediaMost = 3.2e9
	// mediaText is the most bytes of the number as the record writes it: the canvas server rounds it to microseconds, some
	// 17 characters at most. A longer one is not read.
	mediaText = 32
)

// frameMedia reads a frames record's `media`: a finite number of seconds, above 0 and under mediaMost. 0: none, or one
// that is none of those (a string, a bool, an object, a number past a double or not under mediaMost, a negative one, a long one).
func frameMedia(raw json.RawMessage) float64 {
	if len(raw) == 0 || len(raw) > mediaText {
		return 0
	}
	v, err := strconv.ParseFloat(string(raw), 64) // the record is JSON: a value that parses so is a JSON number
	if err != nil || math.IsNaN(v) || math.IsInf(v, 0) || v <= 0 || v >= mediaMost {
		return 0
	}
	return v
}

// mediaLine is the record that tells the page when the device rendered the frame p is a part of, the first time a part of
// that frame goes; nil when p is no frame's, the page was told, or the device did not say.
func mediaLine(p *parcel) []byte {
	s, ok := p.of.(*strip)
	if !ok || !s.frame {
		return nil
	}
	g := s.grid
	if s.seq != g.sent || s.seq <= g.since || g.told == s.seq {
		return nil
	}
	g.told = s.seq
	if g.sentMedia == 0 {
		return nil
	}
	line, err := json.Marshal(struct {
		Source string  `json:"source"`
		Index  uint8   `json:"index"`
		Seq    uint32  `json:"seq"`
		Media  float64 `json:"media"`
	}{"media", g.index, s.seq, g.sentMedia})
	if err != nil {
		return nil
	}
	return append(line, '\n')
}

// tellMedia says the line over the connection for talk, unless that holds more than a little already: the frame then goes
// without it.
func (w *sender) tellMedia(line []byte) {
	if line == nil || w.t == nil {
		return
	}
	w.t.mu.Lock()
	talk := w.t.talk
	w.t.mu.Unlock()
	if talk == nil || talk.link.unsent() > talkRoom {
		return
	}
	if talk.write(opBinary, []byte{kindMedia}, line) != nil {
		_ = talk.conn.Close()
	}
}
