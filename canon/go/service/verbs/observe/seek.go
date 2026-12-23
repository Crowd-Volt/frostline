package observeverbs

import (
	"context"

	"frostline/ports"
	"frostline/service"
)

// Seek looks for q's label on the screen the observer reads, as `find` does: waiting for it, with --drawn until it holds ink, and
// scrolling to it. It does not decide what none or many matches are: NoMatch and Ambiguous say so in find's words.
func (v *Verbs) Seek(ctx context.Context, c *service.Request, obs ports.Observer, q service.SeekQuery) (service.Found, *service.Failure) {
	r := v.begin(c, "tap")
	r.scale = obs.TimeScale()
	args := &findArgs{Label: &q.Label, Contains: &q.Contains, Drawn: &q.Drawn, Unique: &q.Unique, Scroll: &q.Scroll,
		ScrollDir: &q.ScrollDir, Indexed: q.Indexed}
	if q.Scroll > 0 && v.Pages == nil && !q.Unique {
		return service.Found{}, fail("usage", "tap --scroll moves the screen, and this core has no swipe to move it with yet")
	}
	found, report, f := v.seek(ctx, c, r, obs, args, q.Wait)
	if f != nil {
		return service.Found{}, f
	}
	return service.Found{Screen: found.screen, Hits: found.hits, Drawn: found.drawn, ByOCR: found.byOCR, Report: report}, nil
}

// NoMatch is the failure of a search that found nothing.
func (v *Verbs) NoMatch(label string, found *service.Found) *service.Failure {
	return noMatch(label, &found.Screen, found.Report)
}

// Ambiguous is the failure of a search for one match that found several.
func (v *Verbs) Ambiguous(found *service.Found) *service.Failure {
	return ambiguous(&found.Screen, found.Hits)
}

// findArgs is what a search for a label asks of the screen: the label, whether a substring will do, whether it must be drawn, whether
// exactly one match is wanted, and how far to scroll for it.
type findArgs struct {
	Label     *string
	Contains  *bool
	Drawn     *bool
	Unique    *bool
	Scroll    *int64
	ScrollDir *string
	Indexed   bool
}
