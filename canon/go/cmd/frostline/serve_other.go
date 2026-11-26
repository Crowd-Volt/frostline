//go:build !linux

package main

import (
	"context"

	"frostline/render"
)

// serveImplementation is false where there is no box: serve runs on Linux only.
func (app *frontend) serveImplementation() (bool, error) { return false, nil }

func (app *frontend) runServe(_ context.Context, _ string, _ []string, _ bool) int {
	return commandError("serve", false, render.ClientUsage, "serve runs on the box", "run frostline serve on the box", 2)
}
