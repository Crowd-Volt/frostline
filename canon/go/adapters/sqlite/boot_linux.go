package sqlite

import (
	"context"
	"fmt"
	"os"
)

func kernelBootID(ctx context.Context) (string, error) {
	if err := ctx.Err(); err != nil {
		return "", fmt.Errorf("sqlite: boot lookup cancelled: %w", err)
	}
	raw, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return "", fmt.Errorf("sqlite: read boot_id: %w", err)
	}
	return string(raw), nil
}
