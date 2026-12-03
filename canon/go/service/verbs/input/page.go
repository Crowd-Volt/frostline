package inputverbs

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

// Pager is what find --scroll swipes with: the swipe verb itself, called with the find's own call (its caller, its device, its
// deadline), so a page is journaled and sent once like any swipe, and a device that is not the caller's refuses it as it would refuse
// the swipe. A page drags to rest: no start kick, no waiting for the screen to settle (find reads it after its own pause); pageSwipe sends it so.
func (v *Verbs) Pager(catalog *schema.Catalog) service.Pager {
	return pagerOver(v.Serve(&pageSwipe{swipe: v.Swipe()}), catalog)
}

func pagerOver(swipe service.Handler, catalog *schema.Catalog) service.Pager {
	decode := service.SchemaDecoder(catalog, "swipe")
	return func(ctx context.Context, c *service.Request, n int, x0, y0, x1, y1 float64, ms int64) error {
		body, err := json.Marshal(map[string]any{"x1": x0, "y1": y0, "x2": x1, "y2": y1, "ms": ms, "curve": "pan"})
		if err != nil {
			return fmt.Errorf("plan a page: %w", err)
		}
		args, err := decode(body)
		if err != nil {
			return fmt.Errorf("plan a page: %w", err)
		}
		var out, errs bytes.Buffer
		page := *c
		page.Verb, page.Args, page.Stdout, page.Stderr = "swipe", args, &out, &errs
		page.RequestID = pageRequest(c.RequestID, n)
		page.Output, page.Reply = wire.OutputJSON, wire.ReplyText
		page.Commit = func() error { return nil }
		if outcome, err := swipe(ctx, &page); err != nil || outcome.Code != 0 {
			return errors.New(pageFailure(out.Bytes(), errs.Bytes()))
		}
		return nil
	}
}

// pageRequest is the request id of one page: the find's own, hashed with the page's number, so each page is its own input and the
// request log (one id sends at most one plan) never takes a second page for a repeat of the first. It is 32 characters of [0-9a-f].
func pageRequest(find model.RequestID, page int) model.RequestID {
	sum := sha256.Sum256([]byte("find-scroll/" + string(find) + "/" + strconv.Itoa(page)))
	return model.RequestID(hex.EncodeToString(sum[:16]))
}

// pageFailure is why a page's swipe failed, in the swipe's own words.
func pageFailure(out, errs []byte) string {
	var reply struct {
		Message string `json:"message"`
	}
	if json.Unmarshal(bytes.TrimSpace(out), &reply) == nil && reply.Message != "" {
		return reply.Message
	}
	if text := strings.TrimSpace(string(errs)); text != "" {
		return text
	}
	return "the swipe failed"
}
