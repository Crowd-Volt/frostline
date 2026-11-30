//go:build linux

package appstore

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

// ExtractTree expands the tar a client made of one folder (a test's products, a directory it reads) into dst, a folder of the
// core's own, with the limits of an app folder's archive: the descriptor is copied once into a private file of the core's
// (never read twice), then every entry is checked and written as extractTree does. It is ports.TreeExtractor.
func ExtractTree(ctx context.Context, copyIn func(dst io.Writer, limit int64) (int64, error), limit int64, dst string,
	admit func(entries int) error) error {
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("extract the folder: %w", err)
	}
	copyFile, err := os.CreateTemp(filepath.Dir(dst), ".tree-*.tar")
	if err != nil {
		return fmt.Errorf("make the private copy: %w", err)
	}
	defer func() { _ = os.Remove(copyFile.Name()); _ = copyFile.Close() }()
	size, err := copyIn(copyFile, limit)
	if err != nil {
		return fmt.Errorf("copy the folder: %w", err)
	}
	if admit != nil {
		entries, countErr := countTree(copyFile, size)
		if countErr != nil {
			return countErr
		}
		if admitErr := admit(entries); admitErr != nil {
			return admitErr
		}
	}
	if err := os.MkdirAll(dst, dirMode); err != nil {
		return fmt.Errorf("make the folder: %w", err)
	}
	return extractTree(copyFile, size, dst)
}
