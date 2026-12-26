package inputverbs

import (
	"slices"
	"strings"
	"testing"
)

func TestSceneAsksForRowsAhead(t *testing.T) {
	src := &tapFeed{}
	readSceneAsks(t.Context(), strings.NewReader("touch\n{\"rows_ahead\":874}\n{\"other\":1}\n[]\n\n{\"rows_ahead\":\"x\"}\n{\"rows_ahead\":99999}\n{\"rows_ahead\":-5}"), src)
	if want := []int{874, sceneRowsMost, 0}; !slices.Equal(src.rows, want) {
		t.Fatalf("asked for %v, not %v", src.rows, want)
	}
	long := &tapFeed{}
	readSceneAsks(t.Context(), strings.NewReader("{\"rows_ahead\":1}\n"+strings.Repeat("x", 1<<20)+"\n{\"rows_ahead\":2}\n"), long)
	if want := []int{1}; !slices.Equal(long.rows, want) { // read to its end all the same: the session goes on until then
		t.Fatalf("asked for %v, not %v", long.rows, want)
	}
}
