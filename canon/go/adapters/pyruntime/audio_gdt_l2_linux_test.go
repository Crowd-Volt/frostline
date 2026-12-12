package pyruntime

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
)

// L2-a: Python's frostline_audio.copy sized its header from the file's length and then stopped at the first short read, so
// it wrote a header that claims more frames than the file holds. Go copies all or nothing: a capture that ends before its
// size says it does leaves no device.wav, no temporary file, and no device.json beside it.
func TestAShortAudioReadWritesNoFileAndNoHeaderThatClaimsMore(t *testing.T) {
	folder := t.TempDir()
	dst, err := os.Open(folder) //nolint:gosec // the test's own folder
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dst.Close() }()
	held := append(make([]byte, wavHeader), bytes.Repeat([]byte{1, 2, 3, 4}, 100)...) // 100 frames on disk
	claimed := int64(wavHeader + 4*1000)                                              // the size says 1000
	n, err := KeepAudio(dst, bytes.NewReader(held), claimed, []byte(`{"rate": 24000}`), 3600)
	if err == nil {
		t.Fatalf("a capture shorter than its size was copied: %d bytes", n)
	}
	entries, _ := os.ReadDir(folder)
	for _, e := range entries {
		t.Errorf("the failed copy left %s in %s", e.Name(), filepath.Base(folder))
	}
}
