package main

import (
	"bytes"
	"context"
	"io"

	"frostline/api/wire"
	"frostline/service"
)

// lookWithoutSocket runs look through the legacy (Python) route, for a device that has no resident control socket. A text
// reply is what the legacy run prints. A typed reply (the device broker's callers, Code Mode) takes that output as its result.
func (b *legacyBridge) lookWithoutSocket(ctx context.Context, c *service.Call) service.Outcome {
	c.SelfRecorded = true
	if c.Reply != wire.ReplyTyped {
		return b.run(ctx, c, true)
	}
	var body bytes.Buffer
	stdout := c.Stdout
	c.Stdout = &body
	outcome := b.run(ctx, c, true)
	c.Stdout = stdout
	if outcome.Code != 0 || outcome.Err != nil || body.Len() > wire.MaxFrame-4096 {
		if stdout != nil {
			_, _ = io.Copy(stdout, &body)
		}
		return outcome
	}
	outcome.Result = bytes.TrimSpace(body.Bytes())
	return outcome
}

// screenshotWithoutSocket runs screenshot through the legacy (Python) route, for a device that has no resident control
// socket (canary 5n: an install whose launch did not publish one). The Python CLI captures from the device's files; a
// caller-supplied path is written into a private core directory and handed to the caller as an artifact, as before #1447.
func (b *legacyBridge) screenshotWithoutSocket(ctx context.Context, c *service.Call) service.Outcome {
	c.SelfRecorded = true
	return b.run(ctx, c, false)
}
