package remote

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"frostline/api/https"
)

// What the line counts: each request the box stored, and all of a blob it already had.
func TestUploadProgressAddsUpToTheSize(t *testing.T) {
	r := newRig(t, nil)
	path := filepath.Join(t.TempDir(), "blob")
	size := https.MaxBlobRequest + 1<<20
	writeRandom(t, path, size)
	f, err := os.Open(path) //nolint:gosec // G304: the test's own file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	for _, want := range [][]int64{{https.MaxBlobRequest, 1 << 20}, {int64(size)}} {
		var got []int64
		ctx := https.WithUploadProgress(context.Background(), func(n int64) { got = append(got, n) })
		if _, err = r.caller.client.Upload(ctx, f); err != nil || !slices.Equal(got, want) {
			t.Fatalf("reported %v, want %v: %v", got, want, err)
		}
	}
}
