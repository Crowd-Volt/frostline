package logs

import (
	"io"
	"runtime"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// sparseLog is a file the guest made sparse: size bytes of zeros and a newline at the end, or none.
type sparseLog struct {
	size    int64
	newline bool
}

func (s sparseLog) Size() int64 { return s.size }

func (s sparseLog) ReadAt(p []byte, off int64) (int, error) {
	if off >= s.size {
		return 0, io.EOF
	}
	n := int(min(int64(len(p)), s.size-off))
	clear(p[:n])
	if s.newline && off+int64(n) == s.size {
		p[n-1] = '\n'
	}
	if n < len(p) {
		return n, io.EOF
	}
	return n, nil
}

// heapGrowth is the most the heap grew while fn ran, in bytes (sampled every millisecond).
func heapGrowth(fn func()) uint64 {
	var before runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	var highest atomic.Uint64
	done := make(chan struct{})
	var sampler sync.WaitGroup
	sampler.Add(1)
	go func() {
		defer sampler.Done()
		var peak runtime.MemStats
		for {
			select {
			case <-done:
				return
			default:
				runtime.ReadMemStats(&peak)
				highest.Store(max(highest.Load(), peak.HeapAlloc))
				time.Sleep(time.Millisecond)
			}
		}
	}()
	fn()
	close(done)
	sampler.Wait()
	return highest.Load() - min(highest.Load(), before.HeapAlloc)
}

// A line that never ends is a prefix and a length, however long the guest made it: a tail read of 300 MiB of one line costs a few
// blocks of memory, not the whole line more than once.
func TestOneEnormousLineCostsAFewBlocksOfMemory(t *testing.T) { // not parallel: it measures the heap
	const size = 300 << 20
	for name, f := range map[string]sparseLog{"live": {size: size, newline: true}, "no newline": {size: size}} {
		grown := heapGrowth(func() {
			lines, _, _, _, err := lastLines(f, 5, nil, 0, 0)
			if err != nil || len(lines) > 1 {
				t.Errorf("%s: %d lines, %v", name, len(lines), err)
			}
			for _, line := range lines {
				if len(line) > LiveLineMax {
					t.Errorf("%s: a line of %d bytes", name, len(line))
				}
			}
		})
		if grown > 64<<20 {
			t.Errorf("%s: a live tail read grew the heap by %d MiB", name, grown>>20)
		}
	}
	f := sparseLog{size: size, newline: true}
	grown := heapGrowth(func() {
		for _, read := range []*RunRead{{Grep: rx("\x00")}, {Head: 5}} {
			got, err := ReadRun(f, read)
			if err != nil || len(got.Lines) != 1 || len(got.Lines[0]) > LineMax {
				t.Errorf("a run's tail read: %d lines, %v", len(got.Lines), err)
			}
		}
	})
	if grown > 64<<20 {
		t.Errorf("a run's read grew the heap by %d MiB", grown>>20)
	}
}

func TestReadsStopAtTheirReplyBound(t *testing.T) {
	t.Parallel()
	// 4 MiB of one-byte lines and a want of a million: a million lines come back, the last ones, and the read says nothing was cut
	data := make([]byte, 4<<20)
	for i := range data {
		data[i] = '\n'
		if i%2 == 0 {
			data[i] = 'x'
		}
	}
	got, _, _, cut, err := lastLines(memFile(data), 1_000_000, nil, 0, 0)
	if err != nil || len(got) != 1_000_000 || cut {
		t.Fatalf("%d lines, cut %v, %v", len(got), cut, err)
	}
}
