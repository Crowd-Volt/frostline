package https

import (
	"context"
	"errors"
	"net/http"
	"sync/atomic"
	"testing"
)

// A space refusal (507) is not retried: more attempts cannot make room.
func TestSpaceRefusalIsNotRetried(t *testing.T) {
	var heads atomic.Int32
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodHead {
				heads.Add(1)
				refuse(w, KindSpace, "the box is full")
				return
			}
			next.ServeHTTP(w, r)
		})
	}})
	_, err := h.client.Upload(context.Background(), tempFile(t, []byte("x")))
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindSpace || heads.Load() != 1 {
		t.Fatalf("want one space refusal, got %v after %d HEADs", err, heads.Load())
	}
}
