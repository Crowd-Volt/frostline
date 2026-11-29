package hostfacts

import (
	"context"
	"fmt"
	"time"

	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// PublishRefRows writes the legacy reference frame named by the host session
// record. It holds the device input lock from the generation read to the
// write, so a mutating action cannot interleave with a publication.
func (s *ObservationSession) PublishRefRows(ctx context.Context, scope string, authorize func() error) ([]observe.RefRow, uint64, model.Geometry, error) {
	return publishRefRows(ctx, &s.session, s.device, refSource{tree: func(ctx context.Context) (validated.Tree, model.Geometry, error) { return s.uprightTree(ctx, false) }, check: s.Check}, scope, authorize)
}

// refSource is the live evidence a publication needs: the upright tree, and a
// recheck that the host and resident identities did not change.
type refSource struct {
	tree  func(context.Context) (validated.Tree, model.Geometry, error)
	check func(context.Context) error
}

func publishRefRows(ctx context.Context, session *ControlSession, device model.DeviceID, source refSource, scope string, authorize func() error) ([]observe.RefRow, uint64, model.Geometry, error) {
	lock, err := LockRefInput(ctx, session, device)
	if err != nil {
		return nil, 0, model.Geometry{}, err
	}
	defer func() { _ = lock.Close() }()
	tree, geometry, err := source.tree(ctx)
	if err != nil {
		return nil, 0, model.Geometry{}, err
	}
	dir, name, err := refFrameDir(session)
	if err != nil {
		return nil, 0, model.Geometry{}, err
	}
	defer func() { _ = dir.Close() }()
	gen, err := nextRefGeneration(dir, name, session.Endpoint.UID)
	if err != nil {
		return nil, 0, model.Geometry{}, err
	}
	rows, err := tree.RefRows(observe.LabelOptions{Width: int(geometry.Width), Height: int(geometry.Height),
		Orientation: geometry.Orientation}, scope, gen)
	if err != nil {
		return nil, 0, model.Geometry{}, fmt.Errorf("build screen refs: %w", err)
	}
	if checkErr := source.check(ctx); checkErr != nil {
		return nil, 0, model.Geometry{}, checkErr
	}
	frame := observe.RefFrame{Active: true, Scope: scope, Generation: gen, Time: float64(time.Now().UnixNano()) / 1e9,
		Rows: make(map[string]observe.RefRow, len(rows))}
	for i := range rows {
		row := &rows[i]
		frame.Rows[row.Base] = *row
	}
	if authErr := authorize(); authErr != nil {
		return nil, 0, model.Geometry{}, fmt.Errorf("authorize ref publication: %w", authErr)
	}
	if writeErr := writeRefDoc(dir, name, &frame); writeErr != nil {
		return nil, 0, model.Geometry{}, writeErr
	}
	return rows, gen, geometry, nil
}
