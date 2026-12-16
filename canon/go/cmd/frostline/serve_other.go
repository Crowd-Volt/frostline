//go:build !linux

package main

import (
	"context"

	"frostline/render"
)

func (app *frontend) runServe(context.Context, string, []string, bool) int {
	return app.refuseServe(false, render.ClientUsage, "serve runs on the box", "run frostline serve on the box")
}
