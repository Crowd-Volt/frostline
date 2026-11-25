package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/adapters/hostfacts"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/schema"
	"frostline/service/tap"
)

var tapLocator = locator.New()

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
	width, height := e.session.Geometry.Bounds(model.SpaceInterface)
	labels := tree.Labels(observe.LabelOptions{Width: int(width), Height: int(height), Verbose: true}).Labels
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
	if args.Locate == nil {
		return model.Point{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap needs a live screen row")
	}
	rows := make([]locator.Row, 0, len(labels))
	for i := range labels {
		row := &labels[i]
		point := model.Point{X: float64(row.X), Y: float64(row.Y), Space: model.SpaceInterface}
		rows = append(rows, locator.Row{Label: &row.Label, Role: row.Role, Center: point})
	}
	result, err := tapLocator.Locate(rows, *args.Locate, float64(width), float64(height), locator.InteractiveTarget)
	if err != nil {
		return model.Point{}, fmt.Errorf("locate tap target: %w", err)
	}
	if !result.Resolved {
		return model.Point{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap locator is ambiguous")
	}
	return rows[result.Candidates[0].Index].Center, nil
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
	return point, pickErr == nil, nil
}

// recordReady tells the reply that, and for how long, the tap waited for a quiet screen.
func (e *tapEvidence) recordReady(quiet *quietResult) {
	if e.ready == nil {
		return
	}
	*e.ready = tap.Ready{Waited: true, Quiet: quiet.Quiet, WaitMS: quiet.Wait.Milliseconds(), LastPresent: quiet.LastPresent}
}

// targetTree reads and validates the live accessibility tree.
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
	return model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "visible tap text unavailable")
}

func (e *tapEvidence) consumeReference(ctx context.Context) error {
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

// appNodes drops the system status bar: its clock and signal labels change on their own, so they are never the tap's effect.
func appNodes(all []locator.Node) []locator.Node {
	nodes := make([]locator.Node, 0, len(all))
	for i := range all {
		if !all[i].StatusBar {
			nodes = append(nodes, all[i])
		}
	}
	return nodes
}

func (e *tapEvidence) verifySnapshot(ctx context.Context) (tap.Verification, error) {
	verified, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	raw, err := e.client.Tree(verified, e.identity, false, false)
	if err != nil {
		return tap.Verification{}, fmt.Errorf("read verification tree: %w", err)
	}
	checked, err := guest.ValidateTree(raw)
	if err != nil {
		return tap.Verification{}, fmt.Errorf("validate verification tree: %w", err)
	}
	tree, ok := checked.Value()
	if !ok {
		return tap.Verification{}, ctrl.ErrProtocol
	}
	all := tree.LocatorNodes()
	nodes, err := json.Marshal(appNodes(all))
	if err != nil {
		return tap.Verification{}, fmt.Errorf("hash verification tree: %w", err)
	}
	capture, err := ctrl.CaptureFrame(verified, e.client.AttachmentExchange(hostfacts.ReceiveControlAttachment), e.identity,
		model.DeviceID(e.session.ID), ctrl.CaptureOptions{TimeoutMS: 500})
	if err != nil {
		return tap.Verification{}, fmt.Errorf("capture tap verification: %w", err)
	}
	return tap.Verification{Nav: locator.NavOf(all), Tree: sha256.Sum256(nodes), Pixels: capture.Receipt.SHA256}, nil
}
