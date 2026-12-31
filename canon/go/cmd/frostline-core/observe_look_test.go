package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"image"
	"image/png"
	"strings"
	"testing"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/guest"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/schema"
	observeverbs "frostline/service/verbs/observe"
)

type lookPixelFixture struct {
	frame       ctrl.Capture
	orientation model.Orientation
}

func (f *lookPixelFixture) Capture(context.Context, ctrl.CaptureOptions) (ctrl.Capture, error) {
	return f.frame, nil
}

func (f *lookPixelFixture) Orientation(context.Context) (model.Orientation, error) {
	return f.orientation, nil
}

func (*lookPixelFixture) LookHistoryKey() string { return "run:resident:2" }

func TestLookBrokerImageAndRememberedPixels(t *testing.T) {
	t.Parallel()
	ctx := t.Context()
	raw := []byte{0, 2, 4, 255, 6, 8, 10, 255}
	pixels, err := guest.ValidatePixels(ctx, bytes.NewReader(raw), image.Pt(2, 1), int64(len(raw)), guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	fixture := lookPixelFixture{frame: ctrl.Capture{Pixels: pixels, Receipt: ctrl.CaptureReceipt{CapturedAt: time.Unix(123, 0)}}, orientation: model.Portrait}
	yes := true
	args := schema.LookArgs{BrokerFrame: &yes, InlinePng: &yes, RememberFrame: &yes}
	var reply lookLabelReply
	if err := addLookPixels(ctx, &fixture, &args, model.Portrait, "", &reply); err != nil {
		t.Fatal(err)
	}
	if reply.Width != 2 || reply.Height != 1 || reply.HistoryKey != "run:resident:2" ||
		!bytes.Equal(reply.Presented, raw) || len(reply.Image) != 0 || reply.SHA256 == "" {
		t.Fatalf("incorrect broker reply: %+v", reply)
	}
	if _, err := png.Decode(bytes.NewReader(reply.InlinePNG)); err != nil {
		t.Fatalf("decode image: %v", err)
	}
	// a CLI look --inline-png (no broker): the picture once, as png_b64 (onboarding audit 12-16: also as image_b64)
	cli := schema.LookArgs{InlinePng: &yes}
	var plain lookLabelReply
	if err := addLookPixels(ctx, &fixture, &cli, model.Portrait, "", &plain); err != nil || len(plain.InlinePNG) == 0 || len(plain.Image) != 0 {
		t.Fatalf("a CLI inline look: %v png_b64 %d B, image_b64 %d B", err, len(plain.InlinePNG), len(plain.Image))
	}
	fixture.orientation = model.LandscapeLeft
	if err := addLookPixels(ctx, &fixture, &args, model.Portrait, "", &reply); !errors.Is(err, ctrl.ErrStale) {
		t.Fatalf("expected orientation fence, got %v", err)
	}
}

func TestLookReadsTheTreeUnlessTheLimitIsZero(t *testing.T) {
	t.Parallel()
	zero, fifty := 0, 50
	zoom := "Continue"
	for name, tc := range map[string]struct {
		limit *int
		args  schema.LookArgs
		want  bool
	}{
		"default limit":        {limit: &fifty, want: true},
		"all labels":           {limit: nil, want: true},
		"labels 0":             {limit: &zero, want: false},
		"labels 0 with a zoom": {args: schema.LookArgs{Zoom: &zoom}, limit: &zero, want: true},
	} {
		if got := observeverbs.ReadsTree(&tc.args, tc.limit); got != tc.want {
			t.Errorf("%s: reads tree = %v, want %v", name, got, tc.want)
		}
	}
	// With no tree read, the visible count is zero, which asks for the pixels and their verdict.
	out := lookLabelReply{}
	if lookVisibleCount(&out) != 0 || !observeverbs.NeedsPixels(&schema.LookArgs{}, lookVisibleCount(&out)) {
		t.Fatal("a look that skipped the tree must capture pixels")
	}
}

func TestLookRowsAreTerminalSafeAndTheStoredRowsStayRaw(t *testing.T) {
	t.Parallel()
	label := "Pay\x1b[31m now\x1b]0;title\a\nnext"
	rows := []observe.RefRow{
		{Label: &label, Role: "button", Base: "@e1", Ref: "@e1~s9", Center: [2]float64{1, 2},
			RefTraits: observe.RefTraits{Value: "a\x1b[2Jb", Placeholder: "p\tq"}, Description: "near '" + label + "'"},
		{Role: "button", Base: "@e2", Ref: "@e2~s9", Description: "unlabeled button 20x20, top, near '\x9b31mred'"},
	}
	public := observe.ProjectRefRows(rows)
	body, err := json.Marshal(public)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range string(body) {
		if r < 0x20 || r == 0x7f || r >= 0x80 && r < 0xa0 {
			t.Fatalf("a control character reached the output: %q in %s", r, body)
		}
	}
	if strings.Contains(string(body), `\u001b`) || strings.Contains(string(body), `\u009b`) {
		t.Fatalf("an escape sequence survived as data: %s", body)
	}
	if got := *public[0].Label; got != "Pay now"+"next" {
		t.Fatalf("label = %q", got)
	}
	if public[0].Value != "ab" || public[0].Placeholder != "pq" {
		t.Fatalf("traits not escaped: %+v", public[0].RefTraits)
	}
	if *rows[0].Label != label || rows[0].Value != "a\x1b[2Jb" {
		t.Fatal("projecting changed the stored rows, which the legacy resolver compares exactly")
	}
}

// What changes in a page's first rows changes the sum of the content on the outer screen of a phone that folds, whose clock stands beside
// them. On every other screen those rows are the clock's.
func TestLookSumsTheFirstRowsOfTheOuterScreen(t *testing.T) {
	t.Parallel()
	for size, counts := range map[image.Point]bool{image.Pt(466, 678): true, image.Pt(669, 951): false, image.Pt(402, 874): false} {
		sums := map[string]bool{}
		for _, title := range []byte{0, 255} {
			raw := make([]byte, size.X*size.Y*4)
			raw[(40*size.X+10)*4] = title
			pixels, err := guest.ValidatePixels(t.Context(), bytes.NewReader(raw), size, int64(len(raw)), guest.RGBA8, sha256.Sum256(raw))
			if err != nil {
				t.Fatal(err)
			}
			fixture := lookPixelFixture{frame: ctrl.Capture{Pixels: pixels, Receipt: ctrl.CaptureReceipt{CapturedAt: time.Unix(123, 0)}}, orientation: model.Portrait}
			reply := lookLabelReply{treeSkipped: true}
			if err := addLookPixels(t.Context(), &fixture, &schema.LookArgs{}, model.Portrait, "", &reply); err != nil {
				t.Fatal(err)
			}
			sums[reply.ContentHash] = true
		}
		if (len(sums) == 2) != counts {
			t.Errorf("%v: a title changed and there are %d sums of the content, want it to count: %v", size, len(sums), counts)
		}
	}
}

// The presented image is attached only for a picture request, a sparse, alarmed or blank screen
// whose tree was read. A look that skipped the tree or asked for a zoom takes the analysis alone.
func TestLookImageAttachmentFollowsThePythonRules(t *testing.T) {
	t.Parallel()
	ctx := t.Context()
	raw := make([]byte, 4*4*4)
	for i := range raw {
		raw[i] = byte(i * 7)
	}
	for i := 3; i < len(raw); i += 4 {
		raw[i] = 255
	}
	pixels, err := guest.ValidatePixels(ctx, bytes.NewReader(raw), image.Pt(4, 4), int64(len(raw)), guest.RGBA8, sha256.Sum256(raw))
	if err != nil {
		t.Fatal(err)
	}
	fixture := lookPixelFixture{frame: ctrl.Capture{Pixels: pixels, Receipt: ctrl.CaptureReceipt{CapturedAt: time.Unix(123, 0)}}, orientation: model.Portrait}
	yes := true
	zoom := "Continue"
	for name, tc := range map[string]struct {
		reason    string
		args      schema.LookArgs
		out       lookLabelReply
		wantImage bool
	}{
		"tree skipped (--labels 0)": {out: lookLabelReply{treeSkipped: true}},
		"tree skipped with --image": {args: schema.LookArgs{Image: &yes}, out: lookLabelReply{treeSkipped: true}, wantImage: true},
		"zoom takes no presented image": {args: schema.LookArgs{Zoom: &zoom},
			out: lookLabelReply{LabelSummary: &observe.LabelSummary{LabelCount: 1}}},
		"sparse tree":       {out: lookLabelReply{LabelSummary: &observe.LabelSummary{LabelCount: 1}}, wantImage: true, reason: "sparse-tree"},
		"busy tree":         {out: lookLabelReply{LabelSummary: &observe.LabelSummary{LabelCount: 5}}},
		"busy with --image": {args: schema.LookArgs{Image: &yes}, out: lookLabelReply{LabelSummary: &observe.LabelSummary{LabelCount: 5}}, wantImage: true},
	} {
		reply := tc.out
		if err := addLookPixels(ctx, &fixture, &tc.args, model.Portrait, "", &reply); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if reply.SHA256 == "" || reply.ContentHash == "" || reply.Blank == nil {
			t.Errorf("%s: the pixel analysis is missing: %+v", name, reply)
		}
		if (len(reply.Image) > 0) != tc.wantImage || reply.ImageReason != tc.reason {
			t.Errorf("%s: image %d bytes reason %q, want image %v reason %q", name, len(reply.Image), reply.ImageReason, tc.wantImage, tc.reason)
		}
	}
}
