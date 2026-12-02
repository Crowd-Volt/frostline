//go:build !linux

package main

import "context"

func (app *frontend) unitCommand(context.Context, []string) (int, bool) { return 0, false }
