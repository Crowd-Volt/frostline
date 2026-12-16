package observeverbs

import (
	"context"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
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

// Now is the frame a `look --now` read: the display's presentation count (seq), read before the picture (the picture is that
// frame or a newer one), and how long before the read the screen last changed. A live view polls with it: the same seq is the
// same screen.
type Now struct {
	AgeMS *float64 `json:"presented_ms_ago,omitempty"`
	Seq   uint64   `json:"seq"`
}

// Presented reads the display's presentation count and the age of its last change (aged false when the age cannot be told);
// ok false when the record cannot be read.
type Presented func(context.Context) (count uint64, age time.Duration, aged, ok bool)

// NowOf is the stamp of a `look --now`, nil for any other look or when the display record cannot be read.
func NowOf(ctx context.Context, c *service.Request, presented Presented) *Now {
	args, ok := service.TypedArguments(c.Args).(*schema.LookArgs)
	if !ok || args == nil || !flag(args.Now) {
		return nil
	}
	seq, age, aged, read := presented(ctx)
	if !read {
		return nil
	}
	out := &Now{Seq: seq}
	if aged {
		ms := float64(age.Microseconds()) / 1_000
		out.AgeMS = &ms
	}
	return out
}

// ReadsTree says the look reads the accessibility tree: it lists labels (limit not 0) or zooms on one.
func ReadsTree(args *schema.LookArgs, limit *int) bool {
	return limit == nil || *limit != 0 || args.Zoom != nil
}

// WantsPixels says the look was asked for a picture.
func WantsPixels(args *schema.LookArgs) bool {
	return args.Zoom != nil || flag(args.Image) || flag(args.InlinePng) || flag(args.BrokerFrame)
}

// NeedsPixels says the look takes a picture: one was asked for, or the screen has fewer than two labels to read.
func NeedsPixels(args *schema.LookArgs, labels int) bool {
	return labels < 2 || WantsPixels(args)
}

// ScreenshotReply is what `look --out` answers.
type ScreenshotReply struct {
	Command     string            `json:"cmd"`
	Frame       *Now              `json:"frame,omitempty"`
	Path        string            `json:"path"`
	SHA256      string            `json:"sha256,omitempty"`
	Width       int               `json:"w"`
	Height      int               `json:"h"`
	PNGBytes    int64             `json:"png_bytes"`
	TotalMS     int64             `json:"total_ms,omitempty"`
	Scale       uint8             `json:"scale,omitempty"`
	Native      bool              `json:"native,omitempty"`
	Orientation model.Orientation `json:"orientation,omitempty"`
	OK          bool              `json:"ok"`
}
