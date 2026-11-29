package redact

import (
	"bytes"
	"testing"
)

var benchLines = [][]byte{
	[]byte("frostline-frame-timing start=294076406000 flush=294076412000 sync=294076422000 render_begin=294076422000 render_end=0 packed=0 copied=0 end=294077873000 clip=0 box=0,0,0,0"),
	[]byte("frostline-sw-sdf-memo hits=0 misses=0 stores=0 wide=0"),
	[]byte("linux-display: frame 3 presented in 12 ms, 402x874 scale 3"),
	[]byte("Hello[1]: app line two with some more text so it is a typical line of a log"),
}

func BenchmarkScrubTypicalLines(b *testing.B) {
	for i := 0; i < b.N; i++ {
		for _, l := range benchLines {
			_ = Scrub(bytes.Clone(l), nil, false)
		}
	}
}
