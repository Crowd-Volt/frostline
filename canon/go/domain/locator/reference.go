package locator

import (
	"errors"
	"fmt"
	"math"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/domain/model"
)

const referenceLifetime = time.Hour

var refPattern = regexp.MustCompile(`^@?e([1-9][0-9]{0,3})(?:~[sg]([1-9][0-9]{0,15}))?$`)

// ErrInvalidReference identifies malformed syntax rather than an expired row.
var ErrInvalidReference = errors.New("invalid screen reference")

// SavedRow is the live-match portion of a row written by look.
type SavedRow struct {
	Label  *string   `json:"label"`
	Role   string    `json:"role"`
	Center []float64 `json:"c"`
}

// SavedScreen is the host-owned row snapshot for one run.
type SavedScreen struct {
	Rows       map[Reference]SavedRow `json:"rows"`
	Scope      string                 `json:"scope"`
	Generation uint64                 `json:"gen"`
	Created    float64                `json:"t"`
	Active     bool                   `json:"active"`
}

// StaleReference explains why the saved observation cannot authorize a point.
type StaleReference struct{ Reason string }

func (e *StaleReference) Error() string { return e.Reason }

// IsReference reports whether text is spelled as a screen reference (`@e3~s1`, `e3`).
func IsReference(text string) bool {
	_, _, err := ParseReference(Reference(text))
	return err == nil
}

// ParseReference accepts both current and historical spellings.
func ParseReference(ref Reference) (Reference, uint64, error) {
	parts := refPattern.FindStringSubmatch(strings.TrimSpace(string(ref)))
	if parts == nil {
		return "", 0, ErrInvalidReference
	}
	gen, _ := strconv.ParseUint(parts[2], 10, 64)
	return Reference("@e" + parts[1]), gen, nil
}

// ResolveReference checks the pinned row against the current row at the same
// ordinal. Inputs retained by callers across a mutation fail closed.
func ResolveReference(ref Reference, frame *SavedScreen, live map[Reference]SavedRow, now time.Time) (model.Point, error) {
	base, generation, err := ParseReference(ref)
	if err != nil {
		return model.Point{}, err
	}
	saved, hasSaved := frame.Rows[base]
	current, hasCurrent := live[base]
	nowSeconds := float64(now.UnixNano()) / float64(time.Second)
	switch {
	case frame.Created <= 0 || frame.Created > nowSeconds || nowSeconds-frame.Created > referenceLifetime.Seconds():
		err = &StaleReference{Reason: fmt.Sprintf("no ref %s: run frostline look --only buttons first", ref)}
	case generation == 0:
		err = &StaleReference{Reason: fmt.Sprintf("a ref must include its screen generation: use %s~s%d from the last response", base, frame.Generation)}
	case generation != frame.Generation:
		err = &StaleReference{Reason: fmt.Sprintf("%s is from screen generation %d (current is %d): the screen changed", ref, generation, frame.Generation)}
	case !frame.Active:
		err = &StaleReference{Reason: fmt.Sprintf("%s expired after a mutating action: use a ref from the last response or run look --only", ref)}
	case !hasSaved:
		err = &StaleReference{Reason: fmt.Sprintf("no ref %s in screen generation %d: run frostline look --only buttons first", ref, generation)}
	case !hasCurrent || !sameSavedRow(&saved, &current):
		err = &StaleReference{Reason: fmt.Sprintf("%s is no longer at its saved target: the screen changed", ref)}
	}
	if err != nil {
		return model.Point{}, err
	}
	return model.Point{X: current.Center[0], Y: current.Center[1], Space: model.SpaceInterface}, nil
}

func sameSavedRow(saved, current *SavedRow) bool {
	return saved.Role == current.Role && saved.Role != "" &&
		(saved.Label == nil && current.Label == nil || saved.Label != nil && current.Label != nil && *saved.Label == *current.Label) &&
		len(saved.Center) == 2 && len(current.Center) == 2 &&
		math.Abs(saved.Center[0]-current.Center[0]) <= 6 && math.Abs(saved.Center[1]-current.Center[1]) <= 6
}
