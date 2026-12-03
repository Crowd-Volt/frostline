package observeverbs

import (
	"context"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

// LookRoutes are the three ways a look reads the screen. The core's composition supplies them: the screen saved as a PNG for the caller
// (--out), the whole accessibility tree (--raw), and the labels, which are what a look is without either.
type LookRoutes struct {
	Out    func(ctx context.Context, c *service.Request, path string, native bool) service.Reply
	Raw    func(ctx context.Context, c *service.Request, diff bool) service.Reply
	Labels func(ctx context.Context, c *service.Request) service.Reply
}

// Look serves look by its arguments: --out reads the pixels only, --raw the tree, anything else the labels.
func Look(ctx context.Context, c *service.Request, r LookRoutes) service.Reply {
	args, ok := service.TypedArguments(c.Args).(*schema.LookArgs)
	if !ok {
		return service.FailCode(wire.CodeUsage, "invalid look arguments").Outcome()
	}
	if refused := LookUsage(c.Args); refused != nil {
		return refused.Outcome()
	}
	switch {
	case args.Out != nil:
		return r.Out(ctx, c, *args.Out, deref(args.Scale) == "native")
	case flag(args.Raw):
		return r.Raw(ctx, c, flag(args.Diff))
	}
	return r.Labels(ctx, c)
}
