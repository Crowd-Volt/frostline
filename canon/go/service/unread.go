package service

import (
	"frostline/domain/locator"
	"frostline/domain/observe"
)

// NavEvidence says what a comparison of two screens proves when before and after are the parts of them that were not read (nil: none).
func NavEvidence(before, after *observe.TreeCut) locator.NavEvidence {
	switch {
	case before == nil && after == nil:
		return locator.NavAll
	case before == nil:
		return locator.NavCame
	case after == nil:
		return locator.NavWent
	case before.SameParts(after):
		return locator.NavSwaps
	}
	return locator.NavNothing
}
