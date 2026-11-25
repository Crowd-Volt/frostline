package guest

import (
	"errors"

	"frostline/adapters/guest/validated"
)

// ErrInvalidPresentation means the control response contained an invalid count.
var ErrInvalidPresentation = errors.New("invalid presentation count")

// ValidatePresentation checks a reported count change. A nil count represents
// a bounded timeout, so the zero returned value contains no evidence.
func ValidatePresentation(observed *uint64, previous validated.PresentCount) (validated.Validated[validated.Presentation], error) {
	if observed == nil {
		return validated.Validated[validated.Presentation]{}, nil
	}
	count := validated.PresentCount(*observed)
	if count == 0 || count == previous {
		return validated.Validated[validated.Presentation]{}, ErrInvalidPresentation
	}
	return validated.MintPresentation(count), nil
}
