package typecheck

import (
	"fmt"

	"frostline/codemode"
)

// SurfaceOf is what the check needs of a kit's Code Mode surface.
func SurfaceOf(surface *codemode.Surface) (*Surface, error) {
	declarations, err := surface.CheckTypes()
	if err != nil {
		return nil, fmt.Errorf("fl.check.d.ts: %w", err)
	}
	return &Surface{
		Declarations: declarations,
		Methods:      surface.MethodPaths(),
		Helpers:      surface.HelperNames(),
		LiteralTypes: surface.LiteralTypes(),
		Meant:        surface.Meant,
	}, nil
}
