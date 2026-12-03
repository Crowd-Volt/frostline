package observe

import "sync"

// LabelMemory is the labels of each caller's last look of each session (`look --diff`): the baseline of the next one.
type LabelMemory struct {
	rows map[string][]LabelRow
	keys []string
	mu   sync.Mutex
}

// LabelDiff is what changed in the labels since the previous look.
type LabelDiff struct {
	Added   []LabelRow `json:"added"`
	Removed []LabelRow `json:"removed"`
}

const maxLabelMemory = 16

// Diff keeps rows as the baseline of the next call for key and says what they add and drop against the previous baseline (nil: none yet,
// this look is the baseline).
func (m *LabelMemory) Diff(key string, rows []LabelRow) *LabelDiff {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.rows == nil {
		m.rows = make(map[string][]LabelRow)
	}
	previous, found := m.rows[key]
	if !found {
		if len(m.keys) == maxLabelMemory {
			delete(m.rows, m.keys[0])
			m.keys = m.keys[1:]
		}
		m.keys = append(m.keys, key)
	}
	m.rows[key] = rows
	if !found {
		return nil
	}
	id := func(r *LabelRow) string { return r.Role + "\x00" + r.Label }
	had, has := map[string]bool{}, map[string]bool{}
	for i := range previous {
		had[id(&previous[i])] = true
	}
	for i := range rows {
		has[id(&rows[i])] = true
	}
	out := &LabelDiff{Added: []LabelRow{}, Removed: []LabelRow{}}
	for i := range rows {
		if !had[id(&rows[i])] {
			out.Added = append(out.Added, rows[i])
		}
	}
	for i := range previous {
		if !has[id(&previous[i])] {
			out.Removed = append(out.Removed, previous[i])
		}
	}
	return out
}
