package observeverbs

import (
	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// AnswerSheet is what a look says of a sheet of iOS's own above the app: what answers it; nothing when none is up. Its labels are among the look's, after the app's.
func AnswerSheet(sheet *observe.SystemSheet, device wire.DeviceID) nextstep.Said {
	if sheet == nil {
		return nextstep.Said{}
	}
	if sheet.Service != observe.FaceIDSheet {
		return nextstep.Words("a sheet of iOS's own (" + sheet.Name + ") is above the app and takes every touch: answer it by its own buttons").Said(string(device))
	}
	return nextstep.Frostline("device", "face-id", "match").Or(nextstep.Frostline("device", "face-id", "no-match")).
		Hint("an app asked for " + sheet.Name + " and iOS's sheet takes every touch until it is answered: match is the enrolled face or finger, no-match another").Said(string(device))
}
