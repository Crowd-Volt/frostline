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
	if err := render.Version(t.Context(), &out, kit, render.VersionView{JSON: true}); err != nil {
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
	if err := render.Version(t.Context(), &out, kit, render.VersionView{JSON: true}); err != nil {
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
	err := render.Version(t.Context(), &out, kit, render.VersionView{JSON: true})
	if err == nil || !errors.Is(err, fs.ErrNotExist) || !strings.Contains(err.Error(), "stack/KIT-VERSION.json") || out.Len() != 0 {
		t.Fatalf("expected missing installed metadata error, got %v and %q", err, out.String())
	}
}

// 0.1 first laptop install: version printed four lines of hashes and the whole source offer. The terminal form is now the
// release and the kit, and one pointer to the offer; --licence prints the offer in full, and the JSON keeps every field.
func TestVersionTerminalIsShortAndPointsToTheLicence(t *testing.T) {
	sha := strings.Repeat("0695e148", 8)
	kit := kitFiles{
		"stack/KIT-VERSION.json": `{"release":"canon 4.38.33.1","format":"4.12.0","content_sha256":"d870883bd337` + strings.Repeat("b", 52) + `"}`,
		"stack/SOURCE-OFFER.json": `{"tarball":"frostline-darling-source-1a0854a94d5c.tar.xz","sha256":"` + sha + `","bytes":28357672,` +
			`"darling_base":"63a2cef292ed0e6e7d493a3bb5f5a9173a00bc45","series":"285 patches in build/series",` +
			`"licences":"GPL-3.0; APSL-2.0 (xnu); ISC-style (libkqueue)","where":"TODO(founder)"}`,
	}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil {
		t.Fatal(err)
	}
	if want := "frostline 4.38.33.1 (kit d870883bd337) · source and licences: frostline version --licence\n"; out.String() != want {
		t.Fatalf("terminal version:\n%s\nwant:\n%s", out.String(), want)
	}
	out.Reset()
	if err := render.Version(t.Context(), &out, kit, render.VersionView{Licence: true}); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		"frostline 4.38.33.1 runs a modified Darling (GPL-3.0, with APSL-2.0 parts)",
		"frostline-darling-source-1a0854a94d5c.tar.xz", "sha256 " + sha, "Darling 63a2cef292ed + series 285 patches in build/series",
		"ask whoever gave you this kit", "GPL-3.0; APSL-2.0 (xnu); ISC-style (libkqueue)", "LICENSE and THIRD-PARTY-NOTICES",
	} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("--licence: no %q in\n%s", want, out.String())
		}
	}
	for _, view := range []render.VersionView{{JSON: true}, {JSON: true, Licence: true}} {
		out.Reset()
		if err := render.Version(t.Context(), &out, kit, view); err != nil {
			t.Fatal(err)
		}
		var got map[string]json.RawMessage
		if err := json.Unmarshal(out.Bytes(), &got); err != nil {
			t.Fatal(err)
		}
		for _, field := range []string{"cmd", "release", "version", "format", "recipe", "kit_content", "source_offer", "ok"} {
			if _, ok := got[field]; !ok {
				t.Errorf("%+v: JSON lost %s: %s", view, field, out.String())
			}
		}
	}
}

// A kit without a source offer still says where the licences are.
func TestVersionLicenceWithoutAnOffer(t *testing.T) {
	kit := kitFiles{"stack/KIT-VERSION.json": `{"release":"canon 4.38","format":"4.12.0","content_sha256":"` + strings.Repeat("a", 64) + `"}`}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{Licence: true}); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "no source offer") || !strings.Contains(out.String(), "LICENSE and THIRD-PARTY-NOTICES") {
		t.Fatalf("--licence without an offer:\n%s", out.String())
	}
}

// Through a context: the box's release and name first, then this machine's client, then the pointer.
func TestContextVersionTerminalLines(t *testing.T) {
	reply := []byte(`{"ok":true,"cmd":"version","release":"canon 4.38.33.1","version":"4.38.33.1","format":"4.12.0","kit_content":"d870883bd337","recipe":"d870883bd337","source_offer":{"tarball":"src.tar.xz","sha256":"` + strings.Repeat("c", 64) + `","where":"ask"}}`)
	front := render.Front{Target: "darwin-arm64", SHA256: "7975ef3b2cc8" + strings.Repeat("0", 52)}
	var out bytes.Buffer
	if err := render.ContextVersion(&out, &render.ContextView{Context: "100.64.7.51", Box: "team-box", Front: front}, reply); err != nil {
		t.Fatal(err)
	}
	want := "frostline 4.38.33.1 (box team-box, kit d870883bd337) · source and licences: frostline version --licence\nthis Mac: client 7975ef3 · connected\n"
	if out.String() != want {
		t.Fatalf("got:\n%s\nwant:\n%s", out.String(), want)
	}
	out.Reset()
	linux := render.ContextView{Context: "one", Box: "one", Front: render.Front{Target: "linux-arm64", SHA256: front.SHA256}}
	linux.Licence = true
	if err := render.ContextVersion(&out, &linux, reply); err != nil || !strings.Contains(out.String(), "sha256 "+strings.Repeat("c", 64)) ||
		strings.Contains(out.String(), "Darling ?") || strings.Contains(out.String(), "client") {
		t.Fatalf("--licence through a context: %v\n%s", err, out.String())
	}
	out.Reset()
	linux.Licence = false
	if err := render.ContextVersion(&out, &linux, reply); err != nil || !strings.Contains(out.String(), "\nthis machine: client 7975ef3 · connected\n") {
		t.Fatalf("linux front: %v\n%s", err, out.String())
	}
	out.Reset()
	linux.JSON, linux.Licence = true, true
	if err := render.ContextVersion(&out, &linux, reply); err != nil || !strings.Contains(out.String(), `"context":"one","front":{"target":"linux-arm64"`) || !strings.Contains(out.String(), `"box":{"ok":true`) {
		t.Fatalf("json: %v %s", err, out.String())
	}
	out.Reset()
	if err := render.FrontLine(&out, front, "team-box"); err != nil || out.String() != "this Mac: client 7975ef3 · box team-box did not answer\n" {
		t.Fatalf("front line: %v %q", err, out.String())
	}
}

func TestVersionMarksAContributorKit(t *testing.T) {
	const mark = "not a release series, built from " + "c0ffee"
	kit := kitFiles{"stack/KIT-VERSION.json": `{"release":"canon4.38.37","format":"4.12.0","not_a_release":"` + mark +
		`","content_sha256":"` + strings.Repeat("a", 64) + `"}`}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{JSON: true}); err != nil {
		t.Fatal(err)
	}
	var got struct {
		Release     *string `json:"release"`
		Version     string  `json:"version"`
		NotARelease string  `json:"not_a_release"`
	}
	if err := json.Unmarshal(out.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if got.Release != nil || got.Version != "4.12.0" || got.NotARelease != mark {
		t.Fatalf("a contributor kit shows a release: %s", out.String())
	}
	out.Reset()
	if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil {
		t.Fatal(err)
	}
	if line := strings.SplitN(out.String(), "\n", 2)[0]; !strings.Contains(line, "NOT A RELEASE: "+mark) || strings.Contains(line, "4.38") {
		t.Fatalf("the terminal line does not say it: %q", line)
	}
}

func TestVersionNamesAReleaseClaim(t *testing.T) {
	const claim = "release claim, not verified against a published digest"
	kit := kitFiles{"stack/KIT-VERSION.json": `{"release":"canon4.38.37","format":"4.12.0","release_claim":"` + claim +
		`","content_sha256":"` + strings.Repeat("a", 64) + `"}`}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil {
		t.Fatal(err)
	}
	// a person reads what the label is, that this command did not check it, and where a check happens
	if line := strings.SplitN(out.String(), "\n", 2)[0]; !strings.Contains(line, "4.38.37") ||
		!strings.Contains(line, "(the kit's own release label, not checked by this command; get.sh checks a release download's signature before it installs)") ||
		!strings.Contains(line, "not checked by this command") {
		t.Fatalf("the terminal line does not name the claim as a person reads it: %q", line)
	}
	var js bytes.Buffer
	if err := render.Version(t.Context(), &js, kit, render.VersionView{JSON: true}); err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(js.Bytes(), &doc); err != nil || doc["release_claim"] != claim {
		t.Fatalf("the JSON field does not keep the seal's words: %s (%v)", js.String(), err)
	}
	if got := render.ClaimShown("another claim"); got != "another claim" {
		t.Fatalf("a claim that is not the seal's is shown as %q", got)
	}
}

// an empty not_a_release is still the mark: present at all means not a release
func TestVersionTakesAnEmptyMarkAsNotARelease(t *testing.T) {
	kit := kitFiles{"stack/KIT-VERSION.json": `{"release":"canon4.38.37","format":"4.12.0","not_a_release":"","content_sha256":"` +
		strings.Repeat("a", 64) + `"}`}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil {
		t.Fatal(err)
	}
	if line := strings.SplitN(out.String(), "\n", 2)[0]; !strings.Contains(line, "NOT A RELEASE") || strings.Contains(line, "4.38") {
		t.Fatalf("an empty mark shows a release: %q", line)
	}
}

// the kit's release mark inside its content (KIT-RELEASE.json) decides: a null mark there, or files that disagree, is no
// release, whatever KIT-VERSION.json says
func TestVersionReadsTheMarkInsideTheContent(t *testing.T) {
	version := `{"release":"canon4.38.37","format":"4.12.0","content_sha256":"` + strings.Repeat("a", 64) + `"}`
	for _, mark := range []string{`{"release":null,"not_a_release":null}`, `{"release":"canon4.38.36"}`, `{not json`} {
		kit := kitFiles{"stack/KIT-VERSION.json": version, "stack/KIT-RELEASE.json": mark}
		var out bytes.Buffer
		if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil {
			t.Fatal(err)
		}
		if line := strings.SplitN(out.String(), "\n", 2)[0]; !strings.Contains(line, "NOT A RELEASE") || strings.Contains(line, "4.38.37") {
			t.Fatalf("%s: %q", mark, line)
		}
	}
	kit := kitFiles{"stack/KIT-VERSION.json": version, "stack/KIT-RELEASE.json": `{"release":"canon4.38.37"}`}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil || strings.Contains(out.String(), "NOT A RELEASE") {
		t.Fatalf("a release kit: %v %q", err, out.String())
	}
}

// a null not_a_release in KIT-VERSION.json is the mark too: its presence, not its value
func TestVersionTakesANullMarkAsNotARelease(t *testing.T) {
	kit := kitFiles{"stack/KIT-VERSION.json": `{"release":"canon4.38.37","format":"4.12.0","not_a_release":null,"content_sha256":"` +
		strings.Repeat("a", 64) + `"}`}
	var out bytes.Buffer
	if err := render.Version(t.Context(), &out, kit, render.VersionView{}); err != nil {
		t.Fatal(err)
	}
	if line := strings.SplitN(out.String(), "\n", 2)[0]; !strings.Contains(line, "NOT A RELEASE") {
		t.Fatalf("a null mark shows a release: %q", line)
	}
}

// assetKit is a kit whose files are also on disk at home: the kit readers `version` names browser assets through.
type assetKit struct {
	kitFiles
	on   map[string]bool
	home string
}

func (kit assetKit) KitAssetPath(_ context.Context, rel string) (string, bool) {
	return kit.home + "/" + rel, kit.on[rel]
}

func TestVersionNamesTheKitsCanvasKitFolder(t *testing.T) {
	meta := kitFiles{"stack/KIT-VERSION.json": `{"release":"canon4.45","format":"4.12.0","content_sha256":"` + strings.Repeat("a", 64) + `"}`}
	both := map[string]bool{"stack/canvaskit/canvaskit.js": true, "stack/canvaskit/canvaskit.wasm": true}
	for _, tc := range []struct {
		name string
		kit  render.KitFiles
		want string
	}{
		{"both files", assetKit{meta, both, "/opt/k"}, `"assets":{"canvaskit":"/opt/k/stack/canvaskit"}`},
		{"one file", assetKit{meta, map[string]bool{"stack/canvaskit/canvaskit.js": true}, "/opt/k"}, ""},
		{"a reader that cannot say where", meta, ""},
	} {
		var out bytes.Buffer
		if err := render.Version(t.Context(), &out, tc.kit, render.VersionView{JSON: true}); err != nil {
			t.Fatal(err)
		}
		if tc.want == "" && strings.Contains(out.String(), `"assets"`) || tc.want != "" && !strings.Contains(out.String(), tc.want) {
			t.Fatalf("%s: %s", tc.name, out.String())
		}
	}
}
