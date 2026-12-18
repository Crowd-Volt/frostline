package main

import (
	"encoding/binary"
	"errors"
	"time"
)

// What the page says it has and shows. Every packet has a number; the page answers with the numbers it has read, and with the
// frame of each device it has painted, so an age told to a person is the age of what they see, not of what a kernel has taken.
// None of it is trusted: a receipt that lies or is missing changes what this one page is sent, and nothing else.

const (
	window      = 256 // packets one receipt speaks of
	receiptHead = 10 + window/8
	shownSize   = 5
	mostOut     = 128 // packets on their way: 150 KB, what a trip of 300 ms carries at 500 KB a second
	leastOut    = 12  // and on the slowest link
)

type sentPacket struct {
	*parcel
	by     *socket // the connection it went on
	at     time.Time
	raw    []byte // to send once more on another connection; nil once that is done
	number uint32
}

type receipts struct {
	out     map[uint32]*sentPacket
	began   time.Time
	since   time.Time     // the first packet that went out after the last receipt
	srtt    time.Duration // from sent to said read
	least   time.Duration // the quickest of them lately: the way itself, with nothing standing in it
	most    int           // packets that may be on their way (allow)
	leastAt time.Time
	jitter  time.Duration
	number  uint32 // the last one sent
	newest  uint32 // the newest one read
	late    int
	total   int
}

func newReceipts(now time.Time) *receipts {
	return &receipts{out: map[uint32]*sentPacket{}, began: now, most: mostOut}
}

func (r *receipts) clock(now time.Time) uint32 { return uint32(now.Sub(r.began) / time.Millisecond) } //nolint:gosec // wraps after 49 days

var errReceipt = errors.New("a receipt that is none")

// take reads one receipt: the newest packet read, the clock it carried, how long the page held it, a bit for each of the window
// packets up to it, and the frame it shows of each device (index, seq). shows is told each of those.
func (r *receipts) take(raw []byte, now time.Time, shows func(index uint8, seq uint32)) error {
	if len(raw) < receiptHead || (len(raw)-receiptHead)%shownSize != 0 {
		return errReceipt
	}
	newest, echoed, held := binary.BigEndian.Uint32(raw), binary.BigEndian.Uint32(raw[4:]), binary.BigEndian.Uint16(raw[8:])
	if newest > r.number {
		return errReceipt
	}
	if newest > r.newest { // a round trip is measured once per packet, also of one that went again meanwhile
		r.newest = newest
		trip := time.Duration(int64(r.clock(now))-int64(echoed)-int64(held)) * time.Millisecond
		if trip > 0 && trip < 20*time.Second {
			if r.srtt == 0 {
				r.srtt, r.jitter = trip, trip/4
			}
			if r.least == 0 || trip <= r.least || now.Sub(r.leastAt) > 20*time.Second {
				r.least, r.leastAt = trip, now
			}
			r.jitter += ((trip - r.srtt).Abs() - r.jitter) / 8
			r.srtt += (trip - r.srtt) / 8
		}
	}
	r.since = time.Time{}
	for i := range uint32(window) {
		if i > newest {
			break
		}
		if raw[10+i/8]>>(i%8)&1 == 1 {
			if p := r.out[newest-i]; p != nil {
				if rd, ok := p.from.(interface{ read(p *parcel) }); ok {
					rd.read(p.parcel)
				}
			}
			delete(r.out, newest-i)
		}
	}
	for at := receiptHead; at < len(raw); at += shownSize {
		shows(raw[at], binary.BigEndian.Uint32(raw[at+1:]))
	}
	return nil
}

// patience is how long a packet may go unanswered before what it carried goes again.
func (r *receipts) patience() time.Duration {
	if r.srtt == 0 {
		return time.Second
	}
	return min(r.srtt+4*r.jitter+100*time.Millisecond, 2*time.Second)
}

// full says the page has as much on its way, or waiting to be read, as it should: more would only wait there.
func (r *receipts) full() bool { return r.waiting() >= r.most }

// allow sets how many packets may be on their way: what a link of rate bytes a second carries in its quickest round trip and a
// little more. Any more would stand in a queue somewhere, in front of the next picture.
func (r *receipts) allow(rate float64) {
	r.most = mostOut
	if r.least > 0 {
		r.most = min(mostOut, max(leastOut, int(rate*(r.least+200*time.Millisecond).Seconds()/packetLimit)))
	}
}

func (r *receipts) waiting() int { return int(r.number - r.newest) }

// quiet says the page answered nothing of what went out for longer than it should take.
func (r *receipts) quiet(now time.Time) bool {
	return !r.since.IsZero() && now.Sub(r.since) > max(2*r.patience(), 600*time.Millisecond)
}

func (r *receipts) sent(p *sentPacket) {
	if r.since.IsZero() {
		r.since = p.at
	}
	r.total++
	r.out[p.number] = p
}

func (r *receipts) overdue(now time.Time, lost func(*sentPacket)) {
	wait := r.patience()
	for n, s := range r.out {
		if now.Sub(s.at) > wait {
			r.late++
			delete(r.out, n)
			lost(s)
		}
	}
}
