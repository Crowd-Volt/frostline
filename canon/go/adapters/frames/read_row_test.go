package frames

import (
	"bytes"
	"errors"
	"testing"
	"testing/iotest"
)

// A capture that holds fewer or more bytes than its rows is told apart from one that could not be read.
func TestRowsOfACaptureOfAnotherSizeAreRefused(t *testing.T) {
	t.Parallel()
	row := make([]byte, 8)
	for _, c := range []struct{ length, rows int }{{0, 0}, {7, 0}, {8, 1}, {15, 1}, {16, 2}} {
		r := iotest.OneByteReader(bytes.NewReader(make([]byte, c.length)))
		for i := range c.rows {
			if whole, err := readRow(r, row); !whole || err != nil {
				t.Fatalf("%d bytes, row %d: whole %v, %v", c.length, i, whole, err)
			}
		}
		if whole, err := readRow(r, row); whole || err != nil {
			t.Errorf("%d bytes held a row more: whole %v, %v", c.length, whole, err)
		}
	}
	if end, err := ended(bytes.NewReader([]byte{1})); end || err != nil {
		t.Errorf("a byte left over: ended %v, %v", end, err)
	}
	if end, err := ended(bytes.NewReader(nil)); !end || err != nil {
		t.Errorf("nothing left over: ended %v, %v", end, err)
	}
	broken := errors.New("broken")
	if whole, err := readRow(iotest.ErrReader(broken), row); whole || !errors.Is(err, broken) {
		t.Errorf("a failed read: whole %v, %v", whole, err)
	}
	if end, err := ended(iotest.ErrReader(broken)); end || !errors.Is(err, broken) {
		t.Errorf("a failed read at the end: ended %v, %v", end, err)
	}
}
