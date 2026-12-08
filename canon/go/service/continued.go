package service

import "context"

// Continued is the launch a new `up` takes the place of on the same device: a relaunch's restart, or open-url's switch to
// Safari. A stop meant for that launch (`down --session ID`, `down --started-before T`) means the new one too: the new
// launch's record keeps both (continues_t_up, continues_sessions).
type Continued struct {
	// Sessions are the replaced launch's id and the ids of the launches it continues.
	Sessions []string
	// Since is when the launch replaced, or the one it continues, began; 0 when the caller does not know it (the new
	// launch then keeps its own start).
	Since float64
}

type continuedKey struct{}

// Continuing marks the context of an `up` that takes the place of a launch.
func Continuing(ctx context.Context, c Continued) context.Context {
	return context.WithValue(ctx, continuedKey{}, c)
}

// ContinuedOf is the launch the context's `up` takes the place of: the zero Continued for a plain `up`.
func ContinuedOf(ctx context.Context) Continued {
	c, _ := ctx.Value(continuedKey{}).(Continued)
	return c
}
