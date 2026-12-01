package main

import (
	"bytes"
	"crypto/sha256"
	"frostline/adapters/workspace/workspacetest"
	"image"
	"image/png"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/pyruntime"
	"frostline/api/wire"
	"frostline/service"
)

func TestPublishCheckedScreenshot(t *testing.T) {
	t.Parallel()
	pixel := []byte{4, 8, 12, 255}
	ctx := t.Context()
	frame, err := guest.ValidatePixels(ctx, bytes.NewReader(pixel), image.Pt(1, 1), int64(len(pixel)), guest.RGBA8, sha256.Sum256(pixel))
	if err != nil {
		t.Fatal(err)
	}
	checked, err := guest.EncodeCapturePNG(ctx, &frame, time.Now(), false)
	if err != nil {
		t.Fatal(err)
	}
	bridge := legacyBridge{r: &pyruntime.Runner{State: t.TempDir()}, procRoot: workspacetest.HostProc(t)}
	var stdout, artifact bytes.Buffer
	call := &service.Request{Stdout: &stdout, Artifact: func(meta wire.Artifact, fd *os.File) error {
		if meta.Name != "path" || meta.Kind != wire.ArtifactFile {
			t.Fatalf("unexpected artifact: %+v", meta)
		}
		_, copyErr := io.Copy(&artifact, fd)
		return copyErr
	}}
	if err := bridge.publishScreenshot(ctx, call, "-", &checked); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "caller.png")
	if err := bridge.publishScreenshot(ctx, call, path, &checked); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(stdout.Bytes(), artifact.Bytes()) {
		t.Fatal("artifact bytes differ from the stdout PNG")
	}
	if _, err := png.Decode(&artifact); err != nil {
		t.Fatalf("decode published PNG: %v", err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatalf("core wrote the caller's destination: %v", err)
	}
}
