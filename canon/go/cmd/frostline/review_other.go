//go:build !linux

package main

import "context"

const reviewsHere = false

func (app *frontend) review(context.Context, []string, bool) int { return 2 }

func (app *frontend) reviewJob(context.Context, []string) (int, bool) { return 0, false }
