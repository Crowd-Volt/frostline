package inputverbs

import (
	"testing"
	"time"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
)

// The effect of a tap is not judged against the rest of a screen: everything above it would look new.
func TestTheRestOfAScreenIsNotTheScreenBeforeATap(t *testing.T) {
	now := time.Unix(1000, 0)
	screen := ports.Screen{App: noTree{}, Orientation: model.Portrait}
	view := labelView{screen: screen, at: now}
	if view.before(now) == nil {
		t.Error("a look from the top is the screen before the tap")
	}
	view.screen.Cut = &observe.TreeCut{Rest: true}
	if view.before(now) != nil {
		t.Error("the rest of a screen was taken for the screen before the tap")
	}
}

type noTree struct{}

func (noTree) LocatorNodes() []locator.Node { return nil }
func (noTree) Named() []locator.Named       { return nil }
func (noTree) Signature() [32]byte          { return [32]byte{} }
