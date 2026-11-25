// Package ax reads accessibility observations through the guest boundary.
package ax

import (
	"context"
	"fmt"
	"frostline/adapters/guest/validated"
	"io"

	"frostline/adapters/guest"
)

const maxReplyBytes = 4 << 20

// ReplyID identifies the observer mailbox response selected by the host.
type ReplyID uint64

// Tree is a validated observer result and the selected file's provenance.
type Tree struct {
	Value  validated.Validated[validated.Tree]
	Source guest.Source
}

// ReadTree reads one mailbox reply through the guest boundary.
func ReadTree(ctx context.Context, dir *guest.Directory, id ReplyID) (Tree, error) {
	data, err := dir.ReadFile(ctx, fmt.Sprintf("frostline-text-result-%d.json", id), maxReplyBytes)
	if err != nil {
		return Tree{}, fmt.Errorf("read observer reply: %w", err)
	}
	raw := make([]byte, data.Len())
	if _, readErr := io.ReadFull(data.Reader(), raw); readErr != nil {
		return Tree{}, fmt.Errorf("copy observer snapshot: %w", readErr)
	}
	tree, err := guest.ValidateTree(raw)
	if err != nil {
		return Tree{}, fmt.Errorf("validate observer reply: %w", err)
	}
	return Tree{Value: tree, Source: data.Source()}, nil
}
