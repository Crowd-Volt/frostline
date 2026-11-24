package sqlite

import (
	"context"
	"fmt"
	"os/exec"
)

func kernelBootID(ctx context.Context) (string, error) {
	raw, err := exec.CommandContext(ctx, "/usr/sbin/sysctl", "-n", "kern.bootsessionuuid").Output()
	if err != nil {
		return "", fmt.Errorf("sqlite: read bootsessionuuid: %w", err)
	}
	return string(raw), nil
}
