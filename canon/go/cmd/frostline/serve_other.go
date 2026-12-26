//go:build !linux

package main

import (
	"context"

	"frostline/domain/nextstep"
	"frostline/render"
)

func (app *frontend) runServe(context.Context, string, []string, bool) int {
	return app.refuseServe(false, render.ClientUsage, "serve runs on the box", nextstep.Words("run serve in a shell on the box"))
}
