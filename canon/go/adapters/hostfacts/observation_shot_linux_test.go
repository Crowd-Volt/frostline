package hostfacts

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"image"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/guest"
)

func TestWriteShotPublishesWithoutReplacing(t *testing.T) {
	ctx := t.Context()
	raw := []byte{0, 2, 4, 255}
	frame, err := guest.ValidatePixels(ctx, bytes.NewReader(raw), image.Pt(1, 1), 4, guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	checked, err := guest.EncodeCapturePNG(ctx, &frame, time.Now(), false)
	if err != nil {
		t.Fatal(err)
	}
	png, valid := checked.Value()
	if !valid {
		t.Fatal("missing checked PNG")
	}
	path := t.TempDir()
	dir, err := os.Open(path) //nolint:gosec // test-owned temporary directory
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	const name = "123456-789.png"
	if writeErr := writeShot(ctx, dir, name, &png, false); writeErr != nil {
		t.Fatal(writeErr)
	}
	before, err := os.ReadFile(filepath.Join(path, name)) //nolint:gosec // test-owned file
	if err != nil {
		t.Fatal(err)
	}
	if writeErr := writeShot(ctx, dir, name, &png, false); !errors.Is(writeErr, syscall.EEXIST) {
		t.Fatalf("replacement result: %v", writeErr)
	}
	after, err := os.ReadFile(filepath.Join(path, name)) //nolint:gosec // test-owned file
	if err != nil || !bytes.Equal(before, after) {
		t.Fatalf("original screenshot changed: %v", err)
	}
	if err = os.WriteFile(filepath.Join(path, name), []byte("old native shot"), 0o600); err != nil {
		t.Fatal(err)
	}
	if replaceErr := writeShot(ctx, dir, name, &png, true); replaceErr != nil {
		t.Fatalf("native overwrite failed: %v", replaceErr)
	}
	replaced, err := os.ReadFile(filepath.Join(path, name)) //nolint:gosec // test-owned file
	if err != nil || !bytes.Equal(before, replaced) {
		t.Fatalf("native overwrite did not publish the new PNG: %v", err)
	}
	files, err := os.ReadDir(path)
	if err != nil || len(files) != 1 {
		t.Fatalf("staging files left in screenshot folder: %v, %v", files, err)
	}
}
