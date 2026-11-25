package locator

import (
	"fmt"
	"math"
	"strings"
)

func rank(row, anchor *Row, q *query, width, height float64) (score float64, why string) {
	role := matchesRole(row, q.role)
	position, bonus := positionFit(row, q.positions, width, height)
	relation, relationWhy := relativeScore(row, anchor, q.relation, width, height)
	switch {
	case q.label != "":
		score, why = labelScore(row, q)
		if q.role != "" {
			if role {
				roleBonus := .15
				if score >= .7 {
					roleBonus = .06
				}
				score, why = min(1, score+roleBonus), addReason(why, "role "+q.role)
			} else {
				score = max(0, score-.25)
			}
		}
		score, why = applyPosition(q, score, why, position, .08+bonus)
		if q.relation != "" {
			if relation > 0 {
				score, why = min(1, score*.6+relation*.45), addReason(why, relationWhy)
			} else {
				score = max(0, score-.30)
			}
		}
		return score, why
	case q.relation != "":
		if relation <= 0 {
			return 0, ""
		}
		score, why = relation, relationWhy
		if q.role != "" {
			if role {
				score, why = min(1, score+.06), addReason(why, "role "+q.role)
			} else {
				score = max(0, score-.40)
			}
		}
		return applyPosition(q, score, why, position, .06+bonus)
	case q.role != "" && !role, len(q.positions) != 0 && !position:
		return 0, ""
	case q.role != "" && len(q.positions) != 0:
		return min(1, threePlaces(.92+bonus)), "role " + q.role + ", pos " + strings.Join(q.positions, " ")
	case q.role != "":
		return .85, "role " + q.role
	case len(q.positions) != 0:
		return threePlaces(.84 + bonus), "pos " + strings.Join(q.positions, " ")
	}
	return 0, ""
}

func applyPosition(q *query, score float64, why string, matches bool, bonus float64) (float64, string) {
	if len(q.positions) == 0 {
		return score, why
	}
	if !matches {
		return max(0, score-.25), why
	}
	return min(1, score+bonus), addReason(why, "pos "+strings.Join(q.positions, " "))
}

func labelScore(row *Row, q *query) (float64, string) {
	name, desc := fold(value(row.Label)), fold(value(row.Description))
	if name != "" {
		switch {
		case name == q.label || name == q.full:
			return 1, "exact label"
		case strings.Contains(name, q.label):
			return threePlaces(.8 + .14*float64(len(q.label))/float64(len(name))), "label contains"
		case len(name) >= 3 && strings.Contains(q.label, name):
			return threePlaces(.76 + .14*float64(len(name))/float64(len(q.label))), "query contains label"
		}
		recall, overlap := wordOverlap(name, q.label)
		if recall > 0 {
			return threePlaces(.35 + .35*recall + .20*overlap), "token overlap"
		}
	}
	if desc != "" {
		if strings.Contains(desc, q.label) {
			return .72, "desc contains"
		}
		recall, _ := wordOverlap(desc, q.label)
		if recall > 0 {
			return threePlaces(.3 + .3*recall), "desc overlap"
		}
	}
	return 0, ""
}

func wordOverlap(text, query string) (recall, overlap float64) {
	textWords, queryWords := wordSet(text), wordSet(query)
	hits := 0
	for word := range queryWords {
		if _, ok := textWords[word]; ok {
			hits++
		}
	}
	if hits == 0 {
		return 0, 0
	}
	return float64(hits) / float64(len(queryWords)), float64(hits) / float64(len(textWords)+len(queryWords)-hits)
}

func wordSet(text string) map[string]struct{} {
	result := map[string]struct{}{}
	for _, word := range strings.Fields(text) {
		result[word] = struct{}{}
	}
	return result
}

func matchesRole(row *Row, role string) bool {
	button := row.Role == "button" || row.Role == "tab"
	switch role {
	case "heading":
		return row.Heading
	case "icon":
		return button && (row.Label == nil || row.Frame != nil && row.Frame.Width <= 64 && row.Frame.Height <= 64)
	case "back":
		return button && (strings.Contains(fold(value(row.Label)), "back") || row.Center.X < 90 && row.Center.Y < 130)
	case "button":
		return button || row.Role == "switch" || row.Role == "link"
	}
	return row.Role == role
}

func positionFit(row *Row, positions []string, width, height float64) (bool, float64) {
	if len(positions) == 0 {
		return true, 0
	}
	x, y := row.Center.X/max(1, width), row.Center.Y/max(1, height)
	tx, ty := .5, .5
	matches := true
	for _, position := range positions {
		switch position {
		case "top":
			ty, matches = 0, matches && y < .38
		case "bottom":
			if ty != 0 {
				ty = 1
			}
			matches = matches && y > .62
		case "left":
			tx, matches = 0, matches && x < .42
		case "right":
			if tx != 0 {
				tx = 1
			}
			matches = matches && x > .58
		case "center":
			matches = matches && x >= .22 && x <= .78 && y >= .22 && y <= .78
		}
	}
	return matches, max(0, .06*(1-min(1, math.Hypot(x-tx, y-ty))))
}

func findAnchor(rows []Row, anchor string) *Row {
	if anchor == "" {
		return nil
	}
	var best *Row
	bestScore := 0.0
	for i := range rows {
		name := fold(value(rows[i].Label))
		switch {
		case name == anchor:
			return &rows[i]
		case strings.Contains(name, anchor):
			if bestScore < .85 {
				best, bestScore = &rows[i], .85
			}
		case bestScore < .6:
			recall, _ := wordOverlap(name, anchor)
			if score := .6 * recall; score > bestScore {
				best, bestScore = &rows[i], score
			}
		}
	}
	if bestScore < .5 {
		return nil
	}
	return best
}

func relativeScore(row, anchor *Row, relation string, width, height float64) (float64, string) {
	if anchor == nil || row == anchor {
		return 0, ""
	}
	dx, dy := row.Center.X-anchor.Center.X, row.Center.Y-anchor.Center.Y
	distance := math.Hypot(dx, dy)
	switch {
	case distance < 2 && value(row.Label) == value(anchor.Label),
		(relation == "below" || relation == "under") && dy <= 4,
		relation == "above" && dy >= -4,
		relation == "left of" && dx >= -4,
		relation == "right of" && dx <= 4:
		return 0, ""
	}
	if a, b := row.Frame, anchor.Frame; a != nil && b != nil {
		distance = math.Hypot(max(0, a.X-b.X-b.Width, b.X-a.X-a.Width), max(0, a.Y-b.Y-b.Height, b.Y-a.Y-a.Height))
	}
	score := max(0, .94-distance/max(1, math.Hypot(width, height))*1.4)
	if (relation == "next to" || relation == "beside") && math.Abs(dy) > 28 {
		score = max(0, score-.25)
	}
	label := []rune(value(anchor.Label))
	why := fmt.Sprintf("%s '%s' (%dpt)", relation, string(label[:min(24, len(label))]), int(math.RoundToEven(distance)))
	return threePlaces(score), why
}
