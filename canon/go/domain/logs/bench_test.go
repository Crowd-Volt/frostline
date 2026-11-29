package logs

import (
	"bytes"
	"fmt"
	"testing"

	"frostline/domain/redact"
)

// A busy stderr.log: mostly the runtime's own lines, the app's few among them.
func busyLog() memFile {
	var b bytes.Buffer
	for i := 0; b.Len() < 480<<10; i++ {
		switch {
		case i%113 == 0:
			fmt.Fprintf(&b, "Hello[1]: app line %d\n", i)
		case i%2 == 0:
			fmt.Fprintf(&b, "frostline-frame-timing start=%d flush=%d sync=%d render_begin=%d render_end=0 packed=0 copied=0 end=%d clip=0 box=0,0,0,0\n", i, i+6, i+16, i+16, i+1467)
		default:
			fmt.Fprintf(&b, "frostline-sw-sdf-memo hits=%d misses=0 stores=0 wide=0\n", i)
		}
	}
	return memFile(b.Bytes())
}

func BenchmarkRunTailOfABusyLog(b *testing.B) {
	f := busyLog()
	for i := 0; i < b.N; i++ {
		if _, err := ReadRun(f, &RunRead{Tail: 40, Scrub: func(p []byte) []byte { return redact.Scrub(p, nil, false) }, Drop: RuntimeLine}); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkLiveTailOfABusyLog(b *testing.B) {
	f := busyLog()
	for i := 0; i < b.N; i++ {
		if _, err := ReadLive(f, f.Size(), &Live{Tail: 40, Level: -1, Hide: true, Scrub: func(p []byte) []byte { return redact.Scrub(p, nil, false) }}); err != nil {
			b.Fatal(err)
		}
	}
}
