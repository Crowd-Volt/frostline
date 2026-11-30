package hostfacts

import (
	"context"

	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
)

// HitsOf asks the observer's hit test about nodes of the tree it read last.
type HitsOf func(ctx context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error)

// HitsOfDevice is the hit test of one device's observer: the same answer ui-tree --hit gives for the nodes asked about, without the
// pass over every visible node (about 0.26 ms a node on a heavy screen). The call reads no tree of its own, so the nodes are those of
// the read made just before it.
func HitsOfDevice(state string, uid uint32, device model.DeviceID, session *ControlSession) HitsOf {
	return func(ctx context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
		return observer{session: &ObservationSession{state: state, device: device, session: *session, uid: uid}}.Hits(ctx, ids)
	}
}

// hitLimit is the most nodes one hit question names (the observer's own cap for a selector's candidates).
const hitLimit = 64

// AnnotateHits says what covers the point aimed at on a tree read without the hit pass: it asks the hit test about the nodes under
// the point and sets its answers on them. A point of no element (Space 0), a point with nothing under it, no asker and an observer
// that cannot answer leave the tree as read: the effect then reports no cover, as for a node the test did not name.
func AnnotateHits(ctx context.Context, tree *validated.Tree, aim model.Point, ask HitsOf) {
	if aim.Space == 0 || ask == nil {
		return
	}
	ids := tree.NodesAt(aim.X, aim.Y)
	if len(ids) == 0 {
		return
	}
	answers, err := ask(ctx, ids[max(0, len(ids)-hitLimit):]) // the innermost nodes come last
	if err != nil {
		return
	}
	given := make(map[observe.NodeID]validated.Hit, len(answers))
	for id, answer := range answers {
		given[id] = validated.Hit{Hit: answer.Hit, By: answer.By, ByCls: answer.ByCls}
	}
	*tree = tree.WithHits(given)
}
