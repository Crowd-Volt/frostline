package https

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"slices"

	"frostline/api/wire"
)

// The bundle verbs of the internal _blob verb (need, assemble) read the member's store by sha, so a token may use them only
// on blobs it holds (REVIEW-1671 finding 1): the manifest and every file it names must be usable by the token. need
// reports an entry the token does not hold as missing, which makes the client send it (a proof, not a second copy);
// assemble refuses one, and binds its output to the token. The other _blob actions are never served over a call.
const manifestRead = 16 << 20

// bundleGuard checks a _blob call before it is sent and returns what to do to its exit frame.
func (s *Server) bundleGuard(ctx context.Context, grant Grant, call *wire.Call) (func(*wire.Exit), error) {
	var args struct {
		Action string `json:"action"`
		SHA    string `json:"sha"`
	}
	if err := json.Unmarshal(call.Args, &args); err != nil || (args.Action != "need" && args.Action != "assemble") {
		return nil, fmt.Errorf("%w: _blob %q is not served to a remote token", ErrScope, args.Action)
	}
	m, err := ParseDigest(args.SHA)
	if err != nil {
		return nil, fmt.Errorf("%w: _blob %s", ErrBlobMissing, args.SHA)
	}
	if !s.usable(grant, m) {
		return nil, fmt.Errorf("_blob %s: %w", args.Action, ErrBlobMissing)
	}
	f, err := s.cfg.Blobs.Open(ctx, m)
	if err != nil {
		return nil, fmt.Errorf("_blob %s: %w", args.Action, err)
	}
	raw, err := io.ReadAll(io.LimitReader(f, manifestRead+1))
	_ = f.Close()
	if err != nil || len(raw) > manifestRead {
		return nil, fmt.Errorf("%w: _blob %s: the manifest is unreadable", ErrBlobMissing, args.Action)
	}
	var doc struct {
		Entries []map[string]json.RawMessage `json:"entries"`
	}
	if err = json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("%w: _blob %s: not a manifest", ErrBlobMissing, args.Action)
	}
	type file struct {
		d Digest
		i int
	}
	var files []file
	for i, entry := range doc.Entries {
		var sum string
		if json.Unmarshal(entry["sha256"], &sum) != nil {
			continue // a directory or a link: the core's own parse decides whether the entry is valid
		}
		d, perr := ParseDigest(sum)
		if perr != nil || d == emptyDigest {
			continue // an empty file has no blob to hold: the client never sends one and the core never reads one
		}
		files = append(files, file{d, i})
	}
	if args.Action == "assemble" {
		for _, f := range files {
			if !s.usable(grant, f.d) {
				return nil, fmt.Errorf("_blob assemble: %w", ErrBlobMissing)
			}
		}
		return func(exit *wire.Exit) {
			var out struct {
				SHA string `json:"sha"`
			}
			if exit.Code == 0 && json.Unmarshal(exit.Result, &out) == nil {
				if d, perr := ParseDigest(out.SHA); perr == nil {
					s.bind(grant, d)
				}
			}
		}, nil
	}
	var mine []int // the first entry of each digest this token does not hold
	seen := map[Digest]bool{}
	for _, f := range files {
		if !seen[f.d] && !s.usable(grant, f.d) {
			mine = append(mine, f.i)
		}
		seen[f.d] = true
	}
	return func(exit *wire.Exit) {
		var out struct {
			Missing []int `json:"missing"`
		}
		if exit.Code != 0 || json.Unmarshal(exit.Result, &out) != nil {
			return
		}
		all := append([]int{}, slices.Compact(slices.Sorted(slices.Values(append(out.Missing, mine...))))...) // [] never null
		if b, merr := json.Marshal(struct {
			Missing []int `json:"missing"`
		}{all}); merr == nil {
			exit.Result = b
		}
	}, nil
}
