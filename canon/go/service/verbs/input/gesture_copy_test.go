package inputverbs

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"frostline/service"
)

func TestBlockedGestureCopyReleasesCallButRetainsWorkerPermit(t *testing.T) {
	t.Parallel()
	source, err := os.CreateTemp(t.TempDir(), "gesture")
	must(t, err)
	defer func() { _ = source.Close() }()
	var copies gestureCopies
	const uid uint32 = 1000
	for range service.MaxCallShare - 1 {
		if !copies.take(uid) {
			t.Fatal("test could not reserve worker permits")
		}
	}
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	started := make(chan struct{})
	resume := make(chan struct{})
	defer close(resume)
	finished := make(chan error, 1)
	go func() {
		finished <- copies.run(ctx, uid, source, func(context.Context, *os.File) error {
			close(started)
			<-resume
			return nil
		})
	}()
	<-started
	cancel()
	select {
	case err := <-finished:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("cancel result: %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("blocked worker retained the call")
	}
	if copies.take(uid) {
		copies.release(uid)
		t.Fatal("abandoned worker released its permit before the read completed")
	}
	must(t, source.Close())
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
