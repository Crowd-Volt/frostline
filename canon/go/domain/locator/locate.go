package locator

import (
	"fmt"
	"math"
	"regexp"
	"slices"
	"strings"

	"frostline/domain/model"
)

// Target states which accessibility rows may be selected.
type Target uint8

// Targets restrict the set selected by a locator.
const (
	AnyTarget Target = iota
	InteractiveTarget
	FieldTarget
)

// Rectangle is a compact observation frame in interface points.
type Rectangle struct {
	X, Y, Width, Height float64
}

// Row is a compact accessibility observation used by scored locators.
type Row struct {
	Frame              *Rectangle
	Label, Description *string
	Reference          Reference
	Role               string
	Center             model.Point
	Heading            bool
}

// Candidate records the selected row and the score explanation.
type Candidate struct {
	Why   string
	Index int
	Score float64
}

// Result contains ranked candidates and the resolution decision. A resolved
// match is the first candidate.
type Result struct {
	Candidates []Candidate
	Resolved   bool
}

// Resolver scores deterministic queries using an initialized relation grammar.
type Resolver struct {
	relative *regexp.Regexp
}

// New creates an accessibility locator.
func New() Resolver {
	return Resolver{relative: regexp.MustCompile(`(?i)\b(next\s+to|near|beside|below|under|above|left\s+of|right\s+of)\s+(.+)$`)}
}

// Locate ranks up to five distinct candidates. It resolves only when the best
// score reaches 0.8 and leads the runner-up by at least 0.2.
func (r Resolver) Locate(rows []Row, text string, width, height float64, target Target) (Result, error) {
	text = strings.TrimSpace(text)
	if text == "" {
		return Result{}, ErrEmptyQuery
	}
	q := parse(text, r.relative)
	anchor := findAnchor(rows, q.anchor)
	scored := make([]Candidate, 0, len(rows))
	for i := range rows {
		row := &rows[i]
		switch target {
		case AnyTarget:
		case InteractiveTarget:
			if row.Role == "text" {
				continue
			}
		case FieldTarget:
			if row.Role != "field" {
				continue
			}
		}
		score, reason := rank(row, anchor, &q, width, height)
		if score > .05 {
			scored = append(scored, Candidate{Index: i, Score: threePlaces(min(score, 1)), Why: reason})
		}
	}
	if q.hasOrdinal {
		rankOrdinal(scored, q.ordinal)
	}
	slices.SortStableFunc(scored, func(a, b Candidate) int {
		switch {
		case a.Score > b.Score:
			return -1
		case a.Score < b.Score:
			return 1
		case rows[a.Index].Role != "text" && rows[b.Index].Role == "text":
			return -1
		case rows[a.Index].Role == "text" && rows[b.Index].Role != "text":
			return 1
		}
		return 0
	})
	candidates := distinctFrames(rows, scored)
	result := Result{Candidates: candidates}
	if len(candidates) > 0 && candidates[0].Score >= .8 {
		second := 0.0
		if len(candidates) > 1 {
			second = candidates[1].Score
		}
		result.Resolved = threePlaces(candidates[0].Score-second) >= .2
	}
	return result, nil
}

func distinctFrames(rows []Row, scored []Candidate) []Candidate {
	type frameKey struct {
		role  string
		frame Rectangle
	}
	var selected []Candidate
	seen := make(map[frameKey]struct{}, 5)
	for _, candidate := range scored {
		row := &rows[candidate.Index]
		if row.Frame != nil {
			key := frameKey{role: row.Role, frame: *row.Frame}
			if _, ok := seen[key]; ok {
				continue
			}
			seen[key] = struct{}{}
		}
		selected = append(selected, candidate)
		if len(selected) == 5 {
			break
		}
	}
	return selected
}

func rankOrdinal(scored []Candidate, ordinal int) {
	chosen, count := -1, 0
	for i := range scored {
		if scored[i].Score >= .45 {
			count++
			if ordinal == -1 || count == ordinal+1 {
				chosen = i
			}
		}
	}
	if ordinal == -1 {
		ordinal = count - 1
	}
	for i := range scored {
		candidate := &scored[i]
		switch {
		case chosen == i:
			candidate.Score = max(candidate.Score, .95)
			candidate.Why = addReason(candidate.Why, fmt.Sprintf("ordinal #%d", ordinal+1))
		case chosen >= 0:
			candidate.Score = min(candidate.Score, .65)
		default:
			candidate.Score = min(candidate.Score, .50)
		}
	}
}

func addReason(why, reason string) string {
	if why == "" {
		return reason
	}
	return why + ", " + reason
}

func threePlaces(score float64) float64 {
	return math.RoundToEven(score*1000) / 1000
}

func value(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
