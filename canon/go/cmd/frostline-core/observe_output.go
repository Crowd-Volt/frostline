package main

import (
	"context"
	"fmt"
	"io"
	"path/filepath"

	"frostline/adapters/guest/validated"
	"frostline/adapters/workspace"
	"frostline/api/wire"
	"frostline/service"
)

// publishScreenshot returns a checked PNG to the caller. Caller-supplied paths
// are published by the caller process using the artifact descriptor.
func (b *legacyBridge) publishScreenshot(ctx context.Context, c *service.Request, path string, checked *validated.Validated[validated.PNG]) error {
	png, ok := checked.Value()
	if !ok {
		return errScreenshotArtifact
	}
	return publishPNG(ctx, c, path, png.Reader(), png.Source().Size)
}

// publishPNG sends the size bytes of a checked screenshot where the caller asked, reading none of one over the cap.
func publishPNG(ctx context.Context, c *service.Request, path string, src io.Reader, size int64) error {
	if size < 1 || size > maxScreenshotBytes {
		return errScreenshotArtifact
	}
	if path == "-" {
		if _, err := io.Copy(cancelWriter{ctx: ctx, dst: c.Stdout}, src); err != nil {
			return fmt.Errorf("stream screenshot: %w", err)
		}
		return nil
	}
	if !filepath.IsAbs(path) {
		return errScreenshotArtifact
	}
	if c.Artifact == nil {
		return errScreenshotArtifact
	}
	// A sealed memory file, not a staged one: no path holds the picture, so a screenshot needs no proof of the private root.
	file, err := workspace.Sealed("frostline-shot", cancelReader{ctx: ctx, r: src}, size)
	if err != nil {
		return fmt.Errorf("stage screenshot: %w", err)
	}
	defer func() { _ = file.Close() }()
	return c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: size}, file)
}
