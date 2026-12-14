package guest

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// linkingReader hands out its first chunk, then calls hook before every later read.
type linkingReader struct {
	hook  func()
	reads int
}

func (r *linkingReader) Read(p []byte) (int, error) {
	if r.reads++; r.reads > 1 {
		r.hook()
	}
	for i := range p {
		p[i] = 'x'
	}
	return len(p), nil
}

// A write that fails (here over its limit) empties the stage before it removes its name: a link the guest made to the stage
// mid-copy is left empty, not holding the writer's pages.
func TestAFailedPublishEmptiesAStageTheGuestLinked(t *testing.T) {
	t.Parallel()
	dir, folder := openTemp(t)
	kept := filepath.Join(folder, "kept")
	linkErr := errors.New("no stage seen")
	src := &linkingReader{hook: func() {
		if linkErr == nil {
			return
		}
		entries, _ := os.ReadDir(folder)
		for _, e := range entries {
			if strings.HasPrefix(e.Name(), ".frostline-in-") {
				linkErr = os.Link(filepath.Join(folder, e.Name()), kept)
			}
		}
	}}
	if _, err := dir.PublishFrom(context.Background(), "01.jpg", src, 1<<20); !errors.Is(err, ErrTooLarge) {
		t.Fatalf("over the limit: %v", err)
	}
	if linkErr != nil {
		t.Fatal(linkErr)
	}
	if info, err := os.Stat(kept); err != nil || info.Size() != 0 {
		t.Fatalf("the linked stage %v %v, want it empty", info, err)
	}
	if entries, _ := os.ReadDir(folder); len(entries) != 1 {
		t.Fatalf("left %v", entries)
	}
}
