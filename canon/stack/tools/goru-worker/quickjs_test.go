package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/caffeineduck/goru/language/javascript"
)

// sections lists a module's sections as "ID" or "0:NAME" for a custom one.
func sections(t *testing.T, module []byte) []string {
	t.Helper()
	var out []string
	for at := 8; at < len(module); {
		id := module[at]
		size, n := binary.Uvarint(module[at+1:])
		at += 1 + n
		name := string(rune('0' + id))
		if id == 0 {
			length, m := binary.Uvarint(module[at:])
			name = "0:" + string(module[at+m:at+m+int(length)])
		}
		out = append(out, name)
		at += int(size)
	}
	return out
}

func TestTheWorkersQuickJSHasNoDebugSectionsAndKeepsTheRest(t *testing.T) {
	whole, stripped := javascript.New().Module(), language.Module()
	var kept []string
	for _, name := range sections(t, whole) {
		if !strings.HasPrefix(name, "0:.debug_") {
			kept = append(kept, name)
		}
	}
	got := sections(t, stripped)
	if strings.Join(got, ",") != strings.Join(kept, ",") || len(kept) == len(sections(t, whole)) || !strings.Contains(strings.Join(got, ","), "0:name") {
		t.Fatalf("sections %v, want %v", got, kept)
	}
	for _, bad := range [][]byte{nil, []byte("\x00asm"), []byte("\x00asm\x01\x00\x00\x00\x00\xff"), append([]byte("\x00asm\x01\x00\x00\x00\x00\x05"), 9, 'x')} {
		if !bytes.Equal(withoutDebug(bad), bad) {
			t.Fatalf("%q came back changed", bad)
		}
	}
}

// The compile cache holds no source map, so a worker start reads it back in a few large reads, not two per source map entry.
func TestTheCompileCacheHoldsNoSourceMap(t *testing.T) {
	dir := filepath.Join(t.TempDir(), cacheName)
	if err := fillCache(dir); err != nil {
		t.Fatal(err)
	}
	entries, _ := filepath.Glob(filepath.Join(dir, "*", "*"))
	if len(entries) != 1 {
		t.Fatalf("cache entries %v", entries)
	}
	entry, err := os.ReadFile(entries[0]) // #nosec G304 -- the test's own cache
	if err != nil {
		t.Fatal(err)
	}
	header := 6 + 1 + int(entry[6]) + 4
	functions := int(binary.LittleEndian.Uint32(entry[header-4 : header]))
	at := header + 8*functions
	executable := int(binary.LittleEndian.Uint64(entry[at : at+8])) // #nosec G115 -- the test's own cache
	at += 8 + executable + 4
	if at != len(entry)-1 || entry[at] != 0 {
		t.Fatalf("a source map follows the code: flag %d, %d bytes after it", entry[at], len(entry)-1-at)
	}
}
