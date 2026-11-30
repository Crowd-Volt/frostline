package observe

import (
	"slices"
	"sort"
)

// Python's difflib.get_close_matches, for the labels a failed wait-for or find offers instead (frostline_core.wait_label_hints
// and closest_labels). The scores are SequenceMatcher.ratio over code points, so the same words come back in the same order.

// closeMatches returns the best n of possibilities whose ratio to word is at least cutoff, the highest score first (equal scores:
// the larger string first, as heapq.nlargest orders (score, string) pairs).
func closeMatches(word string, possibilities []string, n int, cutoff float64) []string {
	type scored struct {
		text  string
		score float64
	}
	b := []rune(word)
	matcher := newSequenceMatcher(b)
	var hits []scored
	for _, candidate := range possibilities {
		a := []rune(candidate)
		if matcher.realQuickRatio(a) >= cutoff && matcher.quickRatio(a) >= cutoff {
			if score := matcher.ratio(a); score >= cutoff {
				hits = append(hits, scored{candidate, score})
			}
		}
	}
	sort.SliceStable(hits, func(i, j int) bool {
		if hits[i].score != hits[j].score {
			return hits[i].score > hits[j].score
		}
		return hits[i].text > hits[j].text
	})
	if len(hits) > n {
		hits = hits[:n]
	}
	out := make([]string, len(hits))
	for i := range hits {
		out[i] = hits[i].text
	}
	return out
}

// sequenceMatcher is difflib.SequenceMatcher with seq2 fixed (the word) and no junk function: the automatic junk of a long seq2
// (200 or more elements) is kept.
type sequenceMatcher struct {
	b2j     map[rune][]int
	counts  map[rune]int
	popular map[rune]bool
	b       []rune
}

func newSequenceMatcher(b []rune) *sequenceMatcher {
	m := &sequenceMatcher{b: b, b2j: map[rune][]int{}, counts: map[rune]int{}, popular: map[rune]bool{}}
	for i, r := range b {
		m.b2j[r] = append(m.b2j[r], i)
		m.counts[r]++
	}
	if n := len(b); n >= 200 {
		ntest := n/100 + 1
		for r, indexes := range m.b2j {
			if len(indexes) > ntest {
				m.popular[r] = true
				delete(m.b2j, r)
			}
		}
	}
	return m
}

func (m *sequenceMatcher) realQuickRatio(a []rune) float64 {
	la, lb := len(a), len(m.b)
	return ratioOf(min(la, lb), la+lb)
}

func (m *sequenceMatcher) quickRatio(a []rune) float64 {
	avail := map[rune]int{}
	matches := 0
	for _, r := range a {
		have, seen := avail[r]
		if !seen {
			have = m.counts[r]
		}
		avail[r] = have - 1
		if have > 0 {
			matches++
		}
	}
	return ratioOf(matches, len(a)+len(m.b))
}

func (m *sequenceMatcher) ratio(a []rune) float64 {
	total := 0
	for _, block := range m.matchingBlocks(a) {
		total += block[2]
	}
	return ratioOf(total, len(a)+len(m.b))
}

func ratioOf(matches, length int) float64 {
	if length == 0 {
		return 1.0
	}
	return 2.0 * float64(matches) / float64(length)
}

// longest is find_longest_match over a[alo:ahi] and b[blo:bhi]: the earliest longest block, as (i, j, size).
func (m *sequenceMatcher) longest(a []rune, alo, ahi, blo, bhi int) [3]int {
	besti, bestj, bestsize := alo, blo, 0
	j2len := map[int]int{}
	for i := alo; i < ahi; i++ {
		next := map[int]int{}
		for _, j := range m.b2j[a[i]] {
			if j < blo {
				continue
			}
			if j >= bhi {
				break
			}
			k := j2len[j-1] + 1
			next[j] = k
			if k > bestsize {
				besti, bestj, bestsize = i-k+1, j-k+1, k
			}
		}
		j2len = next
	}
	for besti > alo && bestj > blo && a[besti-1] == m.b[bestj-1] {
		besti, bestj, bestsize = besti-1, bestj-1, bestsize+1
	}
	for besti+bestsize < ahi && bestj+bestsize < bhi && a[besti+bestsize] == m.b[bestj+bestsize] {
		bestsize++
	}
	return [3]int{besti, bestj, bestsize}
}

func (m *sequenceMatcher) matchingBlocks(a []rune) [][3]int {
	type span struct{ alo, ahi, blo, bhi int }
	queue := []span{{0, len(a), 0, len(m.b)}}
	var blocks [][3]int
	for len(queue) > 0 {
		s := queue[len(queue)-1]
		queue = queue[:len(queue)-1]
		found := m.longest(a, s.alo, s.ahi, s.blo, s.bhi)
		i, j, k := found[0], found[1], found[2]
		if k == 0 {
			continue
		}
		blocks = append(blocks, found)
		if s.alo < i && s.blo < j {
			queue = append(queue, span{s.alo, i, s.blo, j})
		}
		if i+k < s.ahi && j+k < s.bhi {
			queue = append(queue, span{i + k, s.ahi, j + k, s.bhi})
		}
	}
	slices.SortFunc(blocks, func(x, y [3]int) int {
		if x[0] != y[0] {
			return x[0] - y[0]
		}
		return x[1] - y[1]
	})
	return blocks
}

// CloseMatches is difflib.get_close_matches, for the words a wrong condition or name is compared with.
func CloseMatches(word string, possibilities []string, n int, cutoff float64) []string {
	return closeMatches(word, possibilities, n, cutoff)
}
