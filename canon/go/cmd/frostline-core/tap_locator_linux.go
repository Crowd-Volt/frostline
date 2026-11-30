package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/adapters/hostfacts"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/schema"
	"frostline/service/tap"
	inputverbs "frostline/service/verbs/input"
)

func (e *tapEvidence) resolveTarget(ctx context.Context, args *schema.TapArgs) (model.Point, error) {
	if args.OcrOnly != nil && *args.OcrOnly {
		return model.Point{}, missingTapText()
	}
	tree, err := e.readTree(ctx)
	if err != nil {
		return model.Point{}, err
	}
	if args.Text != nil {
		point, transient, targetErr := textTarget(&tree, args)
		if targetErr != nil {
			return model.Point{}, targetErr
		}
		e.keepForBefore(ctx, &tree, point)
		if e.session.Geometry.Orientation != model.Portrait {
			return model.Point{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap text needs a portrait observation")
		}
		if e.tapReady && !transient {
			quiet, waitErr := e.waitQuiet(ctx)
			if waitErr != nil {
				return model.Point{}, waitErr
			}
			if quiet.Waited {
				e.recordReady(&quiet)
				moved, again, readErr := e.pickAfterWait(ctx, args)
				if readErr != nil {
					return model.Point{}, readErr
				}
				if !again {
					// The target left while the screen settled: no tap at its old place. The Go tap has no OCR fallback, so it ends
					// where Python's --wait and OCR path ends, in not-found.
					return model.Point{}, missingTapText()
				}
				point = moved
			}
		}
		return point, nil
	}
	if e.session.Geometry.Orientation != model.Portrait {
		return model.Point{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap needs a portrait observation")
	}
	if args.X != nil && args.X.Text != nil {
		frame, readErr := e.savedScreen()
		if readErr != nil {
			return model.Point{}, fmt.Errorf("load tap reference: %w", readErr)
		}
		projected, projectErr := tree.RefRows(observe.LabelOptions{Width: int(e.session.Geometry.Width),
			Height: int(e.session.Geometry.Height), Orientation: e.session.Geometry.Orientation}, frame.Scope, frame.Generation)
		if projectErr != nil {
			return model.Point{}, fmt.Errorf("project live reference rows: %w", projectErr)
		}
		live := make(map[locator.Reference]locator.SavedRow, len(projected))
		for i := range projected {
			row := &projected[i]
			live[locator.Reference(row.Base)] = locator.SavedRow{Label: row.Label, Role: row.Role, Center: row.Center[:]}
		}
		point, resolveErr := locator.ResolveReference(locator.Reference(*args.X.Text), &frame, live, time.Now())
		if resolveErr != nil {
			return model.Point{}, resolveErr
		}
		e.refGeneration = frame.Generation
		return point, nil
	}
	return model.Point{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap needs a live screen row")
}

// readTree and waitQuiet are the live reads; tests replace them.
func (e *tapEvidence) readTree(ctx context.Context) (validated.Tree, error) {
	if e.treeOf != nil {
		return e.treeOf(ctx)
	}
	return e.targetTree(ctx)
}

func (e *tapEvidence) waitQuiet(ctx context.Context) (quietResult, error) {
	if e.quietOf != nil {
		return e.quietOf(ctx)
	}
	return e.waitForQuietScreen(ctx)
}

// pickAfterWait reads the tree again after a wait for a quiet screen. again is false when the target is no longer there.
func (e *tapEvidence) pickAfterWait(ctx context.Context, args *schema.TapArgs) (point model.Point, again bool, err error) {
	tree, err := e.readTree(ctx)
	if err != nil {
		return model.Point{}, false, err
	}
	point, _, pickErr := textTarget(&tree, args)
	e.keepForBefore(ctx, &tree, point) // a point of no element (the target is gone) asks the hit test nothing
	return point, pickErr == nil, nil
}

// recordReady tells the reply that, and for how long, the tap waited for a quiet screen.
func (e *tapEvidence) recordReady(quiet *quietResult) {
	if e.ready == nil {
		return
	}
	*e.ready = tap.Ready{Waited: true, Quiet: quiet.Quiet, WaitMS: quiet.Wait.Milliseconds(), LastPresent: quiet.LastPresent}
}

// targetTree reads and validates the live accessibility tree, without the hit pass over every node (26 to 30 ms, MEASURED t115).
func (e *tapEvidence) targetTree(ctx context.Context) (validated.Tree, error) {
	raw, err := e.client.Tree(ctx, e.identity, false, false)
	if err != nil {
		return validated.Tree{}, fmt.Errorf("read tap target tree: %w", err)
	}
	checked, err := guest.ValidateTree(raw)
	if err != nil {
		return validated.Tree{}, fmt.Errorf("validate tap target tree: %w", err)
	}
	tree, ok := checked.Value()
	if !ok {
		return validated.Tree{}, missingTapText()
	}
	return tree, nil
}

// textTarget picks the node `tap --text` aims at and whether it is transient UI.
func textTarget(tree *validated.Tree, args *schema.TapArgs) (model.Point, bool, error) {
	nodes := tree.LocatorNodes()
	index, ok := locator.Pick(nodes, locator.LabelQuery{Label: *args.Text, Contains: args.Contains != nil && *args.Contains}, args.Nth)
	if !ok {
		return model.Point{}, false, missingTapText()
	}
	node := &nodes[index]
	return *node.Center, node.Transient, nil
}

func missingTapText() error {
	// Python's tap has OCR and a wait for the text to appear: the call goes there before any input.
	return &inputverbs.TapFallbackError{Why: "text-miss", Err: model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "visible tap text unavailable")}
}

func (e *tapEvidence) consumeReference(ctx context.Context) error {
	e.native.noteInput(e.device)
	if e.refGeneration == 0 {
		return nil
	}
	if _, err := hostfacts.ExpireRefFrame(ctx, &e.session, e.device, e.refGeneration); err != nil {
		return model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "tap reference frame changed")
	}
	return nil
}

// savedScreen reads this device's saved reference frame. The device and its host session are paired here, in tapEvidence, and
// nowhere else: every reference-file call of the tap goes through this value, so one device's lock cannot meet another device's
// session. A missing frame is an empty screen, as Python treats it.
func (e *tapEvidence) savedScreen() (locator.SavedScreen, error) {
	frame, err := hostfacts.ReadRefFrame(&e.session)
	if errors.Is(err, os.ErrNotExist) {
		return locator.SavedScreen{}, nil
	}
	if err != nil {
		return locator.SavedScreen{}, fmt.Errorf("read reference frame: %w", err)
	}
	return savedScreenOf(&frame), nil
}

// savedScreenOf is the locator's view of a host reference frame. Row strings stay raw: the locator compares them, nothing prints them.
func savedScreenOf(frame *observe.RefFrame) locator.SavedScreen {
	rows := make(map[locator.Reference]locator.SavedRow, len(frame.Rows))
	for key := range frame.Rows {
		row := frame.Rows[key]
		rows[locator.Reference(key)] = locator.SavedRow{Label: row.Label, Role: row.Role, Center: row.Center[:]}
	}
	return locator.SavedScreen{Rows: rows, Scope: frame.Scope, Generation: frame.Generation, Created: frame.Time, Active: frame.Active}
}

// screenReadLimit bounds one tree read for a tap's effect (a busy app answers late: more than 2 s with five devices on a box).
const screenReadLimit = 10 * time.Second

// keepForBefore keeps the tree the target was picked from, once: the effect's "before" does not read it again (about 30 ms, taplat r1).
func (e *tapEvidence) keepForBefore(ctx context.Context, tree *validated.Tree, aim model.Point) {
	if e.session.Geometry.Orientation != model.Portrait {
		return
	}
	hostfacts.AnnotateHits(ctx, tree, aim, e.hitsOf) // what covers the point aimed at, asked of the nodes under it only
	screen := screenOf(tree, e.session.Geometry, model.Portrait)
	e.fresh = &screen
}

func (e *tapEvidence) readScreen(ctx context.Context, aim model.Point) (tap.Screen, error) {
	if fresh := e.fresh; fresh != nil {
		e.fresh = nil
		return *fresh, nil
	}
	limited, cancel := context.WithTimeout(ctx, screenReadLimit)
	defer cancel()
	tree, err := e.readTree(limited)
	if err != nil {
		return tap.Screen{}, err
	}
	hostfacts.AnnotateHits(limited, &tree, aim, e.hitsOf)
	return screenOf(&tree, e.session.Geometry, e.orientation(limited)), nil
}

// screenOf is what the effect compares of one tree, in the interface points of orientation o.
func screenOf(tree *validated.Tree, display model.Geometry, o model.Orientation) tap.Screen {
	turned := tree.Interface(display, o)
	return tap.Screen{Nodes: turned.LocatorNodes(), Elements: turned.Elements(), Signature: turned.Signature(), Orientation: o, Named: tree.Named()}
}

// adoptOrientation reads the orientation the call starts in. The target resolution and the plan must see the same one.
func (e *tapEvidence) adoptOrientation(ctx context.Context) model.Orientation {
	e.session.Geometry.Orientation = e.orientation(ctx)
	return e.session.Geometry.Orientation
}

// orientation is the scene's orientation now: portrait when the caller works in display points (FROSTLINE_INTERFACE_COORDS=0)
// or the device has published none, and the orientation the call started in when the record cannot be read.
func (e *tapEvidence) orientation(ctx context.Context) model.Orientation {
	if e.displayPoints {
		return model.Portrait
	}
	dir, err := e.open(ctx)
	if err == nil {
		defer func() { _ = dir.Close() }()
		if orientation, readErr := hostfacts.ReadOrientation(ctx, dir); readErr == nil {
			return orientation
		}
	}
	return e.session.Geometry.Orientation
}

// pixelsChanged compares the last capture of the settle with the one taken before the input.
func (e *tapEvidence) pixelsChanged(region *model.Rect) (changed, known bool) {
	return e.pixels.ChangedOutside(&e.before, region)
}
