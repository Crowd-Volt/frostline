package sqlite

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"time"

	"frostline/domain/load"
)

// appCostBuilds is how many builds of one app the cost table keeps (the newest by update): the current one, the one before
// it that a new build starts from, and their uncached rows.
const appCostBuilds = 4

// appCostFresh keeps a build's row whatever the count: the tracker writes the row of a running device once a minute, so what was
// written this lately belongs to a build that runs now. With more than appCostBuilds builds of one app up at once, each write
// dropped another one's row, and none got past a few samples (MEASURED 2026-12-23: seven builds up for two hours, 1 to 4 each).
const appCostFresh = 10 * time.Minute

var (
	bundleRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$`)
	buildRE  = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// ErrAppCostKey is a key the cost table never holds.
var ErrAppCostKey = errors.New("sqlite: invalid app cost key")

func validCostKey(k load.Key) error {
	if !bundleRE.MatchString(k.Bundle) || !buildRE.MatchString(k.Build) {
		return fmt.Errorf("%w: %q %q", ErrAppCostKey, k.Bundle, k.Build)
	}
	return nil
}

// AppCosts returns every kept row of one app (each build, cached and uncached), newest first.
func (s *Store) AppCosts(ctx context.Context, bundle string) (out []load.KeptCost, err error) {
	if !bundleRE.MatchString(bundle) {
		return nil, fmt.Errorf("%w: bundle %q", ErrAppCostKey, bundle)
	}
	rows, err := s.reads().QueryContext(ctx, `SELECT build, uncached, figures, updated FROM app_cost WHERE bundle = ?
		ORDER BY updated DESC, build, uncached`, bundle)
	if err != nil {
		return nil, fmt.Errorf("sqlite: app cost of %s: %w", bundle, err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	for rows.Next() {
		var c load.KeptCost
		var uncached int
		var figures string
		if err := rows.Scan(&c.Key.Build, &uncached, &figures, &c.Updated); err != nil {
			return nil, fmt.Errorf("sqlite: scan app cost of %s: %w", bundle, err)
		}
		c.Key.Bundle, c.Key.Uncached = bundle, uncached == 1
		if err := json.Unmarshal([]byte(figures), &c.Figures); err != nil {
			return nil, corrupt("app cost of %s %s: %v", bundle, c.Key.Build, err)
		}
		out = append(out, c)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("sqlite: app cost of %s: %w", bundle, err)
	}
	return out, nil
}

// SaveAppCost records one key's figures and keeps only the app's appCostBuilds newest builds and those that run now (appCostFresh).
func (s *Store) SaveAppCost(ctx context.Context, k load.Key, f load.Figures) error {
	if err := validCostKey(k); err != nil {
		return err
	}
	figures, err := json.Marshal(f)
	if err != nil {
		return fmt.Errorf("sqlite: app cost figures: %w", err)
	}
	uncached, now := 0, s.opts.Now()
	if k.Uncached {
		uncached = 1
	}
	_, err = s.db.ExecContext(ctx, `INSERT INTO app_cost (bundle, build, uncached, figures, updated) VALUES (?, ?, ?, ?, ?)
		ON CONFLICT (bundle, build, uncached) DO UPDATE SET figures = excluded.figures, updated = excluded.updated`,
		k.Bundle, k.Build, uncached, string(figures), now.UnixMilli())
	if err != nil {
		return fmt.Errorf("sqlite: save app cost of %s: %w", k.Bundle, err)
	}
	_, err = s.db.ExecContext(ctx, `DELETE FROM app_cost WHERE bundle = ? AND updated < ? AND build NOT IN (
		SELECT build FROM app_cost WHERE bundle = ? GROUP BY build ORDER BY max(updated) DESC LIMIT ?)`,
		k.Bundle, now.Add(-appCostFresh).UnixMilli(), k.Bundle, appCostBuilds)
	if err != nil {
		return fmt.Errorf("sqlite: trim app cost of %s: %w", k.Bundle, err)
	}
	return nil
}
