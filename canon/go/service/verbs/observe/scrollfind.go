package observeverbs

import (
	"context"
	"math"
	"time"

	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// scrollSettle is how long the screen is given after a page before it is read again.
const scrollSettle = 500 * time.Millisecond

func deref64(n *int64) int64 {
	if n == nil {
		return 0
	}
	return *n
}

func interfaceScrollers(screen *ports.Screen) []observe.Scroller {
	out := make([]observe.Scroller, len(screen.Scrollers))
	for i := range screen.Scrollers {
		out[i] = screen.Scrollers[i].ToInterface(&screen.Geometry, screen.Orientation)
	}
	return out
}

// scrollFind looks for the label by scrolling to it: up to pages pages, the screen read after each, until a node matches. Which way
// and when to stop come from the scroll view itself (its offset, its range and the direction the offset grows along), not from the
// labels: the search ends when a page moves the offset by less than a point (the end of the content), however often a label repeats.
// Only the largest visible scroll view moves, and the viewport stays where the search stopped, found or not.
func (v *Verbs) scrollFind(ctx context.Context, c *service.Request, r *run, obs ports.Observer, args *findArgs,
	pages int64) (searched, *observe.ScrollReport, *service.Failure) {
	later := deref(args.ScrollDir) != "up"
	report := &observe.ScrollReport{Pages: 0, Stopped: "none", Requested: deref64(args.Scroll)}
	if pages > 0 {
		report.Stopped = "limit"
	}
	screen, err := obs.Read(ctx, false)
	if err != nil {
		return searched{}, report, readFailure(err)
	}
	last := searched{screen: screen}
	var ref *observe.ScrollRef
	for range pages {
		scrollers := interfaceScrollers(&screen)
		var sc *observe.Scroller
		var ax *observe.Axis
		if ref != nil {
			sc, ax = observe.ScrollState(scrollers, ref)
		} else {
			sc, ax = observe.PickScroller(scrollers, later)
		}
		if sc == nil || ax == nil {
			sc, ax = observe.PickScroller(scrollers, later)
		}
		if sc == nil || ax == nil {
			report.Stopped = "no-scroller"
			if biggest, axis := biggestScroller(scrollers); biggest != nil && axis != nil {
				// nothing has room that way: say where the biggest one is
				report.Stopped = "end"
				id := report.ID
				report.Name(biggest, axis)
				report.ID = id
			}
			break
		}
		report.Name(sc, ax)
		if ax.Room(later) <= observe.ScrollMinMove {
			report.Stopped = "end"
			break
		}
		before := numberOf(ax)
		width, height := screen.Geometry.Bounds(model.SpaceInterface)
		x0, y0, x1, y1 := observe.ScrollPlan(sc, ax, later, float64(width), float64(height))
		if v.Pages == nil {
			return last, report, fail("usage", "find --scroll has no swipe to move the screen with")
		}
		if err = v.Pages.Page(ctx, c, report.Pages+1, x0, y0, x1, y1, observe.ScrollSwipeMS); err != nil {
			return last, report, fail("device-failed", "the swipe that scrolls the screen failed: "+err.Error()).WithStep(nextstep.Frostline("status").Hint("is the app still up? Then repeat the call"))
		}
		report.Pages++
		_ = r.clock.Wait(ctx, scrollSettle)
		found, f := v.search(ctx, r, obs, args, r.clock.Now())
		if f != nil {
			return last, report, f
		}
		last, screen = found, found.screen
		ref = &observe.ScrollRef{Class: sc.Class, ID: idKey(sc), Axis: ax.Name, Frame: sc.Frame}
		scrollers = interfaceScrollers(&screen)
		sc2, ax2 := observe.ScrollState(scrollers, ref)
		if sc2 != nil && ax2 != nil {
			report.Moved(ax2)
		}
		if len(found.hits) != 0 {
			report.Stopped = "found"
			return found, report, nil
		}
		if sc2 == nil || ax2 == nil || math.Abs(numberOf(ax2)-before) < observe.ScrollMinMove {
			report.Stopped = "stuck"
			break
		}
		if ax2.Room(later) <= observe.ScrollMinMove {
			report.Stopped = "end" // this page reached the end of the content
			break
		}
	}
	last.hits = nil
	return last, report, nil
}

func idKey(sc *observe.Scroller) string { return observe.IDText(sc.ID) }

func numberOf(ax *observe.Axis) float64 { return observe.NumberFloat(ax.Pos) }

// biggestScroller is the scroll view with the most screen area, and its first axis, of all that are on screen.
func biggestScroller(scrollers []observe.Scroller) (*observe.Scroller, *observe.Axis) {
	var best *observe.Scroller
	var bestAxis *observe.Axis
	bestArea := -1.0
	for i := range scrollers {
		for k := range scrollers[i].Axes {
			area := scrollers[i].Frame[2] * scrollers[i].Frame[3]
			if area > bestArea {
				best, bestAxis, bestArea = &scrollers[i], &scrollers[i].Axes[k], area
			}
		}
	}
	return best, bestAxis
}
