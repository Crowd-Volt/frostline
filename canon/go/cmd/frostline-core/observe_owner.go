package main

import (
	"frostline/api/local"
	"frostline/domain/model"
	observeverbs "frostline/service/verbs/observe"
)

// ownsDevice is observeverbs.OwnsDevice: whether the caller may act as the owner of the run (see there).
func ownsDevice(principal *local.Principal, owner model.Owner) bool {
	return observeverbs.OwnsDevice(principal, owner)
}
