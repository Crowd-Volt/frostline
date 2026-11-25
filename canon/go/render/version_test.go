package render_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io/fs"
	"strings"
	"testing"

	"frostline/render"
)

type kitFiles map[string]string

func (kit kitFiles) ReadKitFile(_ context.Context, name string) ([]byte, error) {
	content, exists := kit[name]
	if !exists {
		return nil, fs.ErrNotExist
	}
	return []byte(content), nil
}

func TestVersionReadsMetadataThroughKitPort(t *testing.T) {
	kit := kitFiles{
		"stack/KIT-VERSION.json":  `{"release":"canon4.37.18","format":"4.12.0","content_sha256":"` + strings.Repeat("a", 64) + `"}`,
		"stack/SOURCE-OFFER.json": `{"where":"TODO"}`,
	}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, true); err != nil {
		t.Fatal(err)
	}
	var version struct {
		Version string `json:"version"`
		Kit     string `json:"kit_content"`
		Offer   struct {
			Where string `json:"where"`
		} `json:"source_offer"`
	}
	if err := json.Unmarshal(out.Bytes(), &version); err != nil {
		t.Fatal(err)
	}
	if version.Version != "4.37.18" || version.Kit != strings.Repeat("a", 12) || version.Offer.Where == "TODO" {
		t.Fatalf("unexpected version metadata: %s", out.String())
	}
}

func TestVersionUsesCompactInstalledMetadata(t *testing.T) {
	kit := kitFiles{
		"stack/KIT-VERSION.json": `{"release":"canon 4.38","format":"4.12.0","content_sha256":"` + strings.Repeat("a", 64) + `"}`,
		"stack/KIT-FILES.json":   `{"release":"canon4.0"}`,
		"stack/core.json":        `{"version":"0.0.0"}`,
	}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, true); err != nil {
		t.Fatal(err)
	}
	var got struct {
		Release string `json:"release"`
		Format  string `json:"format"`
		Recipe  string `json:"recipe"`
		Kit     string `json:"kit_content"`
	}
	if err := json.Unmarshal(out.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if got.Release != "canon 4.38" || got.Format != "4.12.0" || got.Recipe != strings.Repeat("a", 12) || got.Kit != got.Recipe {
		t.Fatalf("unexpected version metadata: %s", out.String())
	}
}

func TestVersionReportsMissingInstalledMetadata(t *testing.T) {
	var out bytes.Buffer
	kit := kitFiles{"stack/KIT-FILES.json": `{"release":"canon4.0"}`}
	err := render.Version(t.Context(), &out, kit, true)
	if err == nil || !errors.Is(err, fs.ErrNotExist) || !strings.Contains(err.Error(), "stack/KIT-VERSION.json") || out.Len() != 0 {
		t.Fatalf("expected missing installed metadata error, got %v and %q", err, out.String())
	}
}
