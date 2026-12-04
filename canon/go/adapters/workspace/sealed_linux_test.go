package workspace

import (
	"errors"
	"strings"
	"testing"
)

func TestSealedRefusesASourceOfAnotherSize(t *testing.T) {
	t.Parallel()
	for _, size := range []int64{3, 5} {
		file, err := Sealed("test", strings.NewReader("four"), size)
		if file != nil || !errors.Is(err, ErrSealedSize) {
			t.Fatalf("size %d: file %v, error %v", size, file, err)
		}
	}
}
