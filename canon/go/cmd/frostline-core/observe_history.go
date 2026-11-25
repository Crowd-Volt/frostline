package main

import (
	"bytes"
	"encoding/json"
	"image"
	"math"
	"sync"

	"frostline/domain/observe"
)

const maxLookHistory = 16

type lookHistoryKey struct {
	session string
	uid     uint32
}

type lookFrame struct {
	key    string
	pixels []byte
	size   image.Point
}

type lookHistory struct {
	recent map[lookHistoryKey]lookFrame
	order  []lookHistoryKey
	mu     sync.Mutex
}

func (h *lookHistory) compare(uid uint32, reply *lookLabelReply) {
	now := reply.frame
	if len(now.pixels) == 0 {
		return
	}
	key := lookHistoryKey{uid: uid, session: now.key}
	h.mu.Lock()
	if h.recent == nil {
		h.recent = make(map[lookHistoryKey]lookFrame)
	}
	previous, found := h.recent[key]
	if !found {
		if len(h.order) == maxLookHistory {
			delete(h.recent, h.order[0])
			h.order = h.order[1:]
		}
		h.order = append(h.order, key)
	}
	h.recent[key] = now
	h.mu.Unlock()
	reply.Changed = json.RawMessage("null")
	if previous.size != now.size || len(previous.pixels) != len(now.pixels) {
		return
	}
	start := 0
	if now.size.Y > now.size.X {
		start = min(59, now.size.Y-1)
	}
	stride := now.size.X * 4
	if bytes.Equal(previous.pixels[start*stride:], now.pixels[start*stride:]) {
		reply.Changed = json.RawMessage("false")
		share := observe.PyFloat(0)
		reply.ChangedShare = &share
		if reply.Verdict != "blank" {
			reply.Verdict = "unchanged"
		}
		return
	}
	reply.Changed = json.RawMessage("true")
	different, count := 0, 0
	for y := start; y < now.size.Y; y += 2 {
		for x := 0; x < now.size.X; x += 2 {
			i := y*stride + x*4
			if !bytes.Equal(previous.pixels[i:i+3], now.pixels[i:i+3]) {
				different++
			}
			count++
		}
	}
	share := observe.PyFloat(math.RoundToEven(10000*float64(different)/float64(count)) / 10000)
	reply.ChangedShare = &share
}
