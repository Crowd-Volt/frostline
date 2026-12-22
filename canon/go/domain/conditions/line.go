package conditions

import (
	"math/rand/v2"
	"time"
)

const (
	// packet is how many bytes one packet carries: what loss counts, and the most a link takes at once.
	packet = 1460
	// minResend is the least time before a lost packet is sent again (Linux's and Darwin's floor of a retransmission timeout).
	minResend = 200 * time.Millisecond
	// maxResends bounds how often one packet is lost in a row.
	maxResends = 6
)

// Outage is a time the link is gone, counted from when the conditions began.
type Outage struct{ Start, End time.Duration }

// outages are the times the link is gone, made one after another from the seed alone, so they do not depend on the traffic.
type outages struct {
	rand       *rand.Rand
	every, dur time.Duration
	last       Outage
}

func (o *outages) at(t time.Duration) (Outage, bool) {
	if o.every <= 0 {
		return Outage{}, false
	}
	for o.last.End <= t {
		// from the end of one to the start of the next: half to one and a half times EVERY; each lasts half to one and a half times FOR
		start := o.last.End + time.Duration((0.5+o.rand.Float64())*float64(o.every))
		o.last = Outage{Start: start, End: start + time.Duration((0.5+o.rand.Float64())*float64(o.dur))}
	}
	return o.last, t >= o.last.Start
}

// Passage is what became of bytes a link took.
type Passage struct {
	// Free is when the link takes the next bytes, Arrives when these reach the other end.
	Free, Arrives time.Duration
	// Packets is how many packets they were, Lost how many times one was lost and sent again.
	Packets, Lost int
}

// Way is one direction of the line. It is used by one caller at a time.
type Way struct {
	line        *Line
	rand        *rand.Rand
	outagesSeen outages
	perByte     float64 // nanoseconds
	busy        time.Duration
}

// Line is the device's one connection to the network, shared by everything the device does.
type Line struct {
	Down, Up *Way
	own      outages
	network  Network
	scale    float64
}

// NewLine is the line of a network. The same seed gives the same outages, and the same losses for the same traffic. scale is how many
// times slower than the line's own clock the device's runs: a network's numbers are in the device's time.
func NewLine(n Network, seed uint64, scale int) *Line {
	line := &Line{network: n, own: newOutages(n, seed, scale), scale: float64(max(1, scale))}
	way := func(kbps int, stream uint64) *Way {
		w := &Way{line: line, rand: rand.New(rand.NewPCG(seed, stream)), outagesSeen: newOutages(n, seed, scale)} //nolint:gosec // a repeatable sequence is the point
		if kbps > 0 {
			w.perByte = 8e6 / float64(kbps) * line.scale
		}
		return w
	}
	line.Down, line.Up = way(n.DownKbps, 1), way(n.UpKbps, 2)
	return line
}

func newOutages(n Network, seed uint64, scale int) outages {
	second := time.Duration(max(1, scale)) * time.Second
	return outages{rand: rand.New(rand.NewPCG(seed, 3)), //nolint:gosec // a repeatable sequence is the point
		every: time.Duration(n.DropEveryS) * second, dur: time.Duration(n.DropForS) * second}
}

// Out says whether the link is gone at t, and the outage that is or comes next. t never goes back.
func (l *Line) Out(t time.Duration) (Outage, bool) { return l.own.at(t) }

// RoundTrip is one round trip on the line, with its jitter.
func (l *Line) RoundTrip() time.Duration { return l.Down.half() + l.Up.half() }

// half is half a round trip with half its jitter.
func (w *Way) half() time.Duration {
	n := w.line.network
	ms := float64(n.DelayMS) + (2*w.rand.Float64()-1)*float64(n.JitterMS)
	return time.Duration(ms / 2 * w.line.scale * float64(time.Millisecond))
}

// Send is what becomes of size bytes offered at the time at. at never goes back.
func (w *Way) Send(at time.Duration, size int) Passage {
	start := max(at, w.busy)
	if o, gone := w.outagesSeen.at(start); gone {
		start = o.End
	}
	out := Passage{Packets: (size + packet - 1) / packet}
	spent := time.Duration(float64(size) * w.perByte)
	var held time.Duration
	if p := w.line.network.LossPct / 100; p > 0 {
		resend := time.Duration(w.line.scale * float64(max(minResend, time.Duration(w.line.network.DelayMS)*time.Millisecond)))
		for range out.Packets {
			for try := 0; try < maxResends && w.rand.Float64() < p; try++ {
				out.Lost++
				held += resend << try
				spent += time.Duration(float64(min(size, packet)) * w.perByte) // it is on the link again
			}
		}
	}
	w.busy = start + spent
	out.Free = w.busy
	out.Arrives = w.busy + w.half() + held
	return out
}
