package rn

import (
	"errors"
	"fmt"
	"io"
	"os"
	"syscall"
)

// readPrivateText reads a small file of the RN state folder: a regular file of the caller's, never a link.
func readPrivateText(path string) (string, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- inside the private state folder
	if err != nil {
		return "", fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || !ownedByCaller(info) {
		return "", errors.New("RN state files must be caller-owned regular files")
	}
	data, err := io.ReadAll(io.LimitReader(file, 4096))
	return string(data), err //nolint:wrapcheck // the stream's own error
}

// writePrivateText replaces a small file of the RN state folder (0600, never through a link).
func writePrivateText(path, text string) error {
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0o600) // #nosec G304 -- inside the private state folder
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || !ownedByCaller(info) {
		return errors.New("RN state files must be caller-owned regular files")
	}
	if err = file.Truncate(0); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	_, err = file.WriteString(text)
	return err //nolint:wrapcheck // the stream's own error
}
