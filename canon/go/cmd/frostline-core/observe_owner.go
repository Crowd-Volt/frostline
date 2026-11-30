package main

import (
	"frostline/domain/model"
	"frostline/domain/principal"
	observeverbs "frostline/service/verbs/observe"
)

// ownsDevice is observeverbs.OwnsDevice: whether the caller may act as the owner of the run (see there).
func ownsDevice(principal *principal.Principal, owner model.Owner) bool {
	return observeverbs.OwnsDevice(principal, owner)
}
