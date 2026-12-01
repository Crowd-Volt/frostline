package main

import (
	"context"
	"errors"
	"fmt"
	"frostline/ports"
	"io"
	"os"
	"path/filepath"

	"frostline/adapters/guest/validated"
	"frostline/service"
)

// publishScreenshot returns a checked PNG to the caller. Caller-supplied paths
// are published by the caller process using the artifact descriptor.
func (b *legacyBridge) publishScreenshot(ctx context.Context, c *service.Request, path string, checked *validated.Validated[validated.PNG]) error {
	png, ok := checked.Value()
	if !ok {
		return errScreenshotArtifact
	}
	source := png.Source()
	if source.Size < 1 || source.Size > maxScreenshotBytes {
		return errScreenshotArtifact
	}
	if path == "-" {
		if _, err := io.Copy(cancelWriter{ctx: ctx, dst: c.Stdout}, png.Reader()); err != nil {
			return fmt.Errorf("stream screenshot: %w", err)
		}
		return nil
	}
	if !filepath.IsAbs(path) {
		return errScreenshotArtifact
	}
	dir, err := b.work().Scratch(ports.ScratchShot)
	if err != nil {
		return err
	}
	defer func() { _ = os.RemoveAll(dir) }()
	file, err := os.OpenFile(filepath.Join(dir, "path.png"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600) //nolint:gosec // fixed name in core-owned quarantine
	if err != nil {
		return fmt.Errorf("stage screenshot: %w", err)
	}
	written, writeErr := io.Copy(cancelWriter{ctx: ctx, dst: file}, png.Reader())
	if err = errors.Join(writeErr, file.Close()); err != nil {
		return fmt.Errorf("stage screenshot: %w", err)
	}
	if written != source.Size {
		return errScreenshotArtifact
	}
	return sendScreenshot(c, dir)
}
