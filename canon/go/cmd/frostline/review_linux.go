package main

import (
	"context"
	"os"

	"frostline/cli/reviewflow"
)

const reviewsHere = true

func (app *frontend) review(ctx context.Context, words []string, jsonMode bool) int {
	return reviewflow.Review(ctx, app.reviewHost(jsonMode), words)
}

// reviewJob is the hidden `frostline _review`: with a folder it is the process that plays one review, without one it answers one
// review.compare or review.flow of a script, whose broker writes the request on stdin.
func (app *frontend) reviewJob(ctx context.Context, argv []string) (int, bool) {
	return reviewflow.Hidden(ctx, argv, app.reviewHost(true), app.stdin)
}

func (app *frontend) reviewHost(jsonMode bool) *reviewflow.Host {
	cwd, _ := os.Getwd()
	return &reviewflow.Host{Stdout: app.stdout, Stderr: app.stderr, Program: app.self(), Environ: os.Environ(), Cwd: cwd, JSON: jsonMode,
		Root: app.uid != nil && app.uid() == 0}
}
