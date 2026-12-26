package main

import (
	"context"

	"frostline/domain/nextstep"
	"frostline/render"
)

// routeReview runs `frostline review`: a workflow of this front on the box, built from the ordinary verbs, as you (cli/reviewflow). The
// phones, the builds and the recordings are there, so a context or another machine is told to run it there.
func (app *frontend) routeReview(ctx context.Context, tokens []string, jsonMode bool, contextName string) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "review" {
		return 0, false
	}
	if contextName != "" || !reviewsHere {
		return writeCommandError(app.stdout, app.stderr, "review", jsonMode, render.ClientUsage,
			"a review runs on the box, beside its builds and recordings: run the same command there, or review.flow in a script",
			nextstep.Frostline("help", "review").Said(app.device), 2), true
	}
	return app.review(ctx, tokens[1:], jsonMode), true
}
