package observeverbs

import (
	"context"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

func (f *failure) export() *service.SeekFailure {
	out := &service.SeekFailure{Kind: f.kind, Message: f.message, Exit: exitCode(f.kind)}
	for _, key := range f.extra.keys {
		out.Fields = append(out.Fields, service.SeekField{Key: key, Value: f.extra.values[key]})
	}
	return out
}

// Seek looks for q's label on the screen the observer reads, as `find` does: waiting for it, with --drawn until it holds ink, and
// scrolling to it. It does not decide what none or many matches are: NoMatch and Ambiguous say so in find's words.
func (v *Verbs) Seek(ctx context.Context, c *service.Request, obs ports.Observer, q service.SeekQuery) (service.Found, *service.SeekFailure) {
	r := v.begin(c, "find")
	r.scale = obs.TimeScale()
	args := &schema.FindArgs{Label: &q.Label, Contains: &q.Contains, Drawn: &q.Drawn, Unique: &q.Unique, Scroll: &q.Scroll,
		ScrollDir: &q.ScrollDir}
	if q.Scroll > 0 && v.Pages == nil && !q.Unique {
		return service.Found{}, fail("usage", "tap-label --scroll moves the screen, and this core has no swipe to move it with yet").export()
	}
	found, report, f := v.seek(ctx, c, r, obs, args, q.Wait)
	if f != nil {
		return service.Found{}, f.export()
	}
	return service.Found{Screen: found.screen, Hits: found.hits, Drawn: found.drawn, ByOCR: found.byOCR, Report: report}, nil
}

// NoMatch is the failure of a search that found nothing.
func (v *Verbs) NoMatch(label string, found *service.Found) *service.SeekFailure {
	return noMatch(label, &found.Screen, found.Report).export()
}

// Ambiguous is the failure of a search for one match that found several.
func (v *Verbs) Ambiguous(found *service.Found) *service.SeekFailure {
	return ambiguous(&found.Screen, found.Hits).export()
}
