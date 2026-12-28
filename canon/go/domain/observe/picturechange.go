package observe

import "slices"

const (
	// CaretStands is longer than a blinking caret's tile ever stands still, in app seconds (half a second at most).
	CaretStands = 1.0
	// LookBefore is how long the picture is watched before an input when something moved within CaretStands, in app seconds: longer than a
	// caret's tile (0.55) or a system spinner's (0.3) stands still, so each of them moves in that time.
	LookBefore = 0.75
	// SpinnerMoves is longer than a system spinner's tile stands still, in app seconds: looks for that long tell a spinner, not yet a caret.
	SpinnerMoves = 0.4
	// StandGap is the longest time between two looks that still is watching, in app seconds. A busy machine can leave a second between them,
	// and a caret or a spinner is then the same in both: what was counted until then begins again.
	StandGap = 0.25
)

// PictureChange says whether the picture differs from the one before an input, for good. Only what already moved before the input is left
// out (a caret, a spinner): a tile that moved then counts once it has stood for a while, as after a caret that went, or once it has
// shown nothing for that long that it showed before and is no spinner's: a letter typed beside a caret, which goes on blinking.
// Any other tile that differs counts at once, one of a spinner that appeared by the input too, though the settle says of both spinners
// that they keep moving. When frames were missing and it was watched for SpinnerMoves only, a tile
// that was not seen to move may still be a caret's: it counts once it has differed for a while, turning or not, as a caret comes back to
// the picture before. Watched for less, any tile may be one that moves. Python: frostline_core.PictureChange.
type PictureChange struct {
	moved      map[int]bool
	base, last []uint32
	stood      []float64
	away       []float64
	fresh      []float64
	paused     []bool
	looks      [][]uint32
	stands     float64
	at         float64
	seen       float64
	longest    float64
	looked     bool
	watched    bool
}

// NewPictureChange compares with base, the tiles before the input. stands is how long a tile that moved before it must stand
// (CaretStands, or less for a caller who waits less).
func NewPictureChange(base []uint32, stands float64) *PictureChange {
	return &PictureChange{base: base, stands: stands, moved: map[int]bool{}}
}

// Before takes one look at t (app seconds) before the input, and says whether the screen has been watched for LookBefore now.
func (p *PictureChange) Before(t float64, tiles []uint32) bool {
	if len(tiles) != len(p.base) {
		return false
	}
	if p.looked && t-p.at <= StandGap {
		p.seen += t - p.at
	} else {
		p.seen = 0
	}
	p.at, p.looked = t, true
	for i, tile := range tiles {
		if tile != p.base[i] {
			p.moved[i] = true
		}
	}
	p.base, p.longest, p.looks = tiles, max(p.longest, p.seen), append(p.looks, tiles)
	p.watched = p.seen >= LookBefore
	return p.watched
}

// Watched says that one look before the input was enough: nothing moves.
func (p *PictureChange) Watched() { p.watched = true }

// FromFirst compares with the first look, not the last: for a command that waits for a change and sends no input, one that comes during
// the looks is a change too. Its tile moved, so it counts once it stands.
func (p *PictureChange) FromFirst() {
	if len(p.looks) != 0 {
		p.base = p.looks[0]
	}
}

// Still says that nothing moved in the picture before the input.
func (p *PictureChange) Still() bool { return p.watched && len(p.moved) == 0 }

// shown says whether one of the looks before the input had this tile at i.
func (p *PictureChange) shown(i int, tile uint32) bool {
	return slices.ContainsFunc(p.looks, func(look []uint32) bool { return look[i] == tile })
}

// blinks says whether tile i has shown nothing for stands that it showed before the input, and stood in that time for longer than a
// spinner's does. A caret that nothing happened to is back at what it showed before within half a second, when the looks before the input
// were enough to have seen it stand.
func (p *PictureChange) blinks(i int, tile uint32, more float64, seen bool) bool {
	if !p.moved[i] || p.longest < SpinnerMoves || !seen || p.shown(i, tile) {
		p.fresh[i], p.paused[i] = 0, false
		return false
	}
	p.fresh[i] += more
	p.paused[i] = p.paused[i] || p.stood[i] >= SpinnerMoves
	return p.paused[i] && p.fresh[i] >= p.stands
}

// Feed takes one look at t (app seconds) after the input and says whether the picture has changed.
func (p *PictureChange) Feed(t float64, tiles []uint32) bool {
	if len(tiles) != len(p.base) {
		return false
	}
	if p.last == nil {
		p.last, p.stood, p.away, p.at = tiles, make([]float64, len(tiles)), make([]float64, len(tiles)), t
		p.fresh, p.paused = make([]float64, len(tiles)), make([]bool, len(tiles))
	}
	more, seen := t-p.at, t-p.at <= StandGap
	changed := false
	for i, tile := range tiles {
		if tile == p.base[i] {
			p.stood[i], p.away[i], p.fresh[i], p.paused[i] = 0, 0, 0, false
			continue
		}
		if p.stood[i] += more; !seen || tile != p.last[i] {
			p.stood[i] = 0
		}
		if p.away[i] += more; !seen || p.last[i] == p.base[i] {
			p.away[i] = 0
		}
		known := !p.moved[i] && (p.watched || p.longest >= SpinnerMoves && p.away[i] >= p.stands)
		blinks := p.blinks(i, tile, more, seen)
		changed = changed || known || blinks || p.stood[i] >= p.stands
	}
	p.last, p.at = tiles, t
	return changed
}
