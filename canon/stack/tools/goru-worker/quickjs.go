package main

// The QuickJS module the worker runs: qjs-wasi.wasm without its DWARF sections. The release carries about 360 KB of .debug_*
// custom sections, and wazero keeps a source map for a module with DWARF lines: 64,100 entries that the compile cache stores
// and that each worker start reads back with two 8-byte read calls each (about 128,000 of its 130,000 reads, MEASURED 12-16;
// 900 ms of CPU on a ZFS box, the largest part of a start on a lab). Nothing uses them: QuickJS names a script's frames itself,
// and a trap in the interpreter still names its function (the name section is kept). The cache key is the module's digest, so a
// cache filled with this module is only ever read by it.

import (
	"encoding/binary"
	"strings"

	"github.com/caffeineduck/goru/language/javascript"
)

// quickJS is goru's JavaScript with the module withoutDebug returns.
type quickJS struct {
	*javascript.JavaScript
	module []byte
}

func (q *quickJS) Module() []byte { return q.module }

// language is the one QuickJS every engine, run and cache of this worker uses.
var language = &quickJS{JavaScript: javascript.New(), module: withoutDebug(javascript.New().Module())} //nolint:gochecknoglobals // the worker's one language, computed once

// withoutDebug is module without its custom sections named .debug_*. A module it cannot read section by section is returned
// whole (it then runs as before, only slower to load).
func withoutDebug(module []byte) []byte {
	if len(module) < 8 || string(module[:4]) != "\x00asm" {
		return module
	}
	out := append(make([]byte, 0, len(module)), module[:8]...)
	for at := 8; at < len(module); {
		start := at
		id := module[at]
		at++
		size, n := binary.Uvarint(module[at:]) // a section size is an unsigned LEB128, which Uvarint reads
		if n <= 0 || size > uint64(len(module)-at-n) {
			return module
		}
		at += n
		end := at + int(size) // #nosec G115 -- bounded by len(module) above
		if id == 0 {
			length, m := binary.Uvarint(module[at:end])
			if m <= 0 || length > uint64(end-at-m) {
				return module
			}
			if strings.HasPrefix(string(module[at+m:at+m+int(length)]), ".debug_") { // #nosec G115 -- bounded above
				at = end
				continue
			}
		}
		out = append(out, module[start:end]...)
		at = end
	}
	return out
}
