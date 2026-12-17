package calllog

import (
	"bytes"
	"encoding/json"
	"sync"

	"frostline/domain/model"
)

// feedDepth is the rows a watcher may fall behind by: past it, rows are dropped for that watcher, never queued without bound
// and never waited for (the call that wrote the row has already answered its caller).
const feedDepth = 64

// maxFeedRow is the longest row a watcher is sent whole; a longer one (a look with a large tree) is sent as its verb, outcome
// and time only.
const maxFeedRow = 256 << 10

// Feed hands each row the log keeps to the watchers of its device as it is written: `live` shows a device's calls beside its
// frames, so a person can watch an agent work. A row says only what the run's record keeps (the same words are left out), and
// never a picture.
type Feed struct {
	watchers map[model.DeviceID]map[chan []byte]struct{}
	mu       sync.Mutex
}

// NewFeed returns a feed with no watchers.
func NewFeed() *Feed { return &Feed{watchers: map[model.DeviceID]map[chan []byte]struct{}{}} }

// Watch returns the rows of device's calls from now on, one JSON object each, and the function that stops them. A watcher that
// falls feedDepth rows behind misses rows; it is never waited for.
func (f *Feed) Watch(device model.DeviceID) (rows <-chan []byte, stop func()) {
	ch := make(chan []byte, feedDepth)
	f.mu.Lock()
	if f.watchers[device] == nil {
		f.watchers[device] = map[chan []byte]struct{}{}
	}
	f.watchers[device][ch] = struct{}{}
	f.mu.Unlock()
	var once sync.Once
	return ch, func() {
		once.Do(func() {
			f.mu.Lock()
			delete(f.watchers[device], ch)
			if len(f.watchers[device]) == 0 {
				delete(f.watchers, device)
			}
			f.mu.Unlock()
		})
	}
}

// watched reports whether device has a watcher: a row nobody watches is not built.
func (f *Feed) watched(device model.DeviceID) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.watchers[device]) > 0
}

// send hands row to device's watchers.
func (f *Feed) send(device model.DeviceID, row []byte) {
	f.mu.Lock()
	defer f.mu.Unlock()
	for ch := range f.watchers[device] {
		select {
		case ch <- row:
		default:
		}
	}
}

// publish sends the kept row to its device's watchers: the record's line less any picture, or its verb, outcome and time when
// that line is too long; either says who made the call (by) and whether a person's hold refused it (status).
func (f *Feed) publish(kept *Row) {
	if f == nil || !f.watched(kept.Device) {
		return
	}
	seen := *kept
	seen.hidden = append(append([]string(nil), kept.hidden...), "png_b64", "image_b64")
	line := seen.encode(1, kept.By, kept.status)
	if line == nil {
		return
	}
	if len(line) > maxFeedRow {
		var head struct {
			Result struct {
				OK    *bool           `json:"ok"`
				Error string          `json:"error,omitempty"`
				MS    json.RawMessage `json:"ms"`
			} `json:"result"`
			T json.RawMessage `json:"t"`
		}
		if json.Unmarshal(line, &head) != nil {
			return
		}
		var short bytes.Buffer
		encoder := json.NewEncoder(&short)
		encoder.SetEscapeHTML(false)
		//nolint:govet // the keys keep the record's order
		if encoder.Encode(struct {
			T      json.RawMessage `json:"t"`
			Argv   []string        `json:"argv"`
			Result any             `json:"result"`
			Cut    bool            `json:"cut"`
			By     string          `json:"by,omitempty"`
			Status string          `json:"status,omitempty"`
		}{head.T, seen.Argv, head.Result, true, kept.By, kept.status}) != nil {
			return
		}
		line = bytes.TrimRight(short.Bytes(), "\n")
	}
	f.send(kept.Device, line)
}
