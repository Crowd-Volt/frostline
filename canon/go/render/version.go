// Package render writes public Frostline responses.
package render

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"path/filepath"
	"regexp"
	"strings"
)

const sourceOfferFallback = "source offer: see LICENSE in the kit (or ask whoever gave you this kit)"

type kitVersion struct {
	Content string `json:"content_sha256"`
	Format  string `json:"format"`
	Release string `json:"release"`
	// ReleaseClaim is a public core's release seal: "release claim, not verified against a published digest".
	ReleaseClaim string `json:"release_claim"`
	// NotARelease is a contributor seal's mark (seal.py seal --not-a-release): "not a release series, built from C". The key's
	// presence is the mark: any value, null and "" included, means not a release.
	NotARelease json.RawMessage `json:"not_a_release"`
}

var errInvalidKitVersion = errors.New("invalid installed kit metadata")

// SealClaim is the release claim a public core's seal writes (seal.py RELEASE_CLAIM, make_kit412.py).
const SealClaim = "release claim, not verified against a published digest"

// ClaimShown is how a person reads a release claim (--version, doctor). The seal's words read as a warning on a fresh install that
// get.sh had checked: an agent flagged them (onboarding-3, 12-16). These keep the negative (SEC-3256: the line shows beside every kit
// sealed --release, whatever route installed it, so it never reads as this kit's provenance) and say where a check happens. The JSON
// field keeps the seal's words.
func ClaimShown(claim string) string {
	if claim == SealClaim {
		return "the kit's own release label, not checked by this command; get.sh checks a release download's signature before it installs"
	}
	return claim
}

type versionInfo struct {
	Command      string           `json:"cmd"`
	Release      *string          `json:"release"`
	Version      *string          `json:"version"`
	Format       *json.RawMessage `json:"format,omitempty"`
	Recipe       *json.RawMessage `json:"recipe,omitempty"`
	KitContent   *json.RawMessage `json:"kit_content,omitempty"`
	NotARelease  *string          `json:"not_a_release,omitempty"`
	ReleaseClaim *string          `json:"release_claim,omitempty"`
	Assets       *versionAssets   `json:"assets,omitempty"`
	SourceOffer  json.RawMessage  `json:"source_offer"`
	OK           bool             `json:"ok"`
}

// KitFiles reads version metadata supplied by the installed kit.
type KitFiles interface {
	ReadKitFile(context.Context, string) ([]byte, error)
}

// KitAssets is a kit reader that can also name where one of the kit's files is on disk: a regular file, not reached through a
// final link. Version names the kit's browser assets (assets.canvaskit) only through one.
type KitAssets interface {
	KitAssetPath(ctx context.Context, rel string) (string, bool)
}

// versionAssets are the kit's files a local server hands to a browser, by folder: canvaskit is the folder of the CanvasKit
// the live canvas draws with (make_kit412.py puts it there from fetch_canvaskit.py; live.py checks its pin before serving it).
type versionAssets struct {
	CanvasKit *string `json:"canvaskit,omitempty"`
}

// assets names the kit's browser assets present on disk, or nil when it has none (a kit made before them) or cannot say where.
func assets(ctx context.Context, kit KitFiles) *versionAssets {
	paths, ok := kit.(KitAssets)
	if !ok {
		return nil
	}
	folder := ""
	for _, rel := range [...]string{"stack/canvaskit/canvaskit.js", "stack/canvaskit/canvaskit.wasm"} {
		path, found := paths.KitAssetPath(ctx, rel)
		if !found {
			return nil
		}
		folder = filepath.Dir(path)
	}
	return &versionAssets{CanvasKit: &folder}
}

// VersionView is what a version call shows: the JSON object (every field, with or without Licence), or one short line, or with
// Licence the source offer of the kit's GPL-licensed parts. JSON is asked for by name (argparse Options.AskedJSON), never
// implied by stdout being no terminal: agents read the one line.
type VersionView struct {
	JSON    bool
	Licence bool
}

// LicencePointer names where the source offer is, at the end of the one terminal line.
const LicencePointer = " · source and licences: frostline version --licence"

// Version renders the release and source offer from the installed kit.
func Version(ctx context.Context, out io.Writer, kit KitFiles, view VersionView) error {
	info := versionInfo{OK: true, Command: "version", SourceOffer: json.RawMessage("null")}
	record, err := readKitVersion(ctx, kit)
	if err != nil {
		return err
	}
	mark := kitMark(ctx, kit, &record)
	info.Version = &record.Format
	if match := regexp.MustCompile(`canon ?(\d+\.\d+(?:\.\d+){0,2})`).FindStringSubmatch(record.Release); match != nil {
		info.Version = &match[1]
		release := "canon " + match[1]
		info.Release = &release
	}
	if mark.NotARelease != nil {
		// a contributor's kit never shows a release number, whatever its release field says
		info.Release, info.Version = nil, &record.Format
		info.NotARelease = mark.NotARelease
	} else if mark.ReleaseClaim != "" {
		info.ReleaseClaim = &mark.ReleaseClaim
	}
	info.Format = rawString(&record.Format)
	info.Recipe = rawString(pinPrefix(record.Content, 12))
	info.KitContent = info.Recipe
	info.SourceOffer = sourceOffer(ctx, kit)
	info.Assets = assets(ctx, kit)
	if view.JSON {
		encoder := json.NewEncoder(out)
		encoder.SetEscapeHTML(false)
		return encoder.Encode(&info)
	}
	if view.Licence {
		return licence(out, &info)
	}
	said := ""
	if info.NotARelease != nil {
		said = " NOT A RELEASE: " + *info.NotARelease
	} else if info.ReleaseClaim != nil {
		said = " (" + ClaimShown(*info.ReleaseClaim) + ")"
	}
	_, err = fmt.Fprintf(out, "frostline %s (kit %s)%s%s\n", release(&info), pin(info.KitContent, "-"), said, LicencePointer)
	return err
}

// KitMark is what the installed kit says about its release: stack/KIT-RELEASE.json (inside the kit's content digest, so one
// edit of a pin file cannot remove it) read with KIT-VERSION.json.
type KitMark struct {
	Release      string
	NotARelease  *string // not a release: a contributor seal's mark, or a mark that cannot be read or files that disagree
	ReleaseClaim string  // a public core's release seal: a claim, not verified against a published digest
	// Unmarked is a kit made before KIT-RELEASE.json existed: its release rests on KIT-VERSION.json alone.
	Unmarked bool
}

type kitReleaseFile struct {
	Release      *string         `json:"release"`
	ReleaseClaim string          `json:"release_claim"`
	NotARelease  json.RawMessage `json:"not_a_release"`
}

// markText is a not_a_release value as text, or nil when the key is absent; its presence is the mark, whatever its value.
func markText(raw json.RawMessage) *string {
	if len(raw) == 0 {
		return nil
	}
	var text string
	if err := json.Unmarshal(raw, &text); err != nil || text == "" {
		text = "not a release (its mark is " + string(raw) + ")"
	}
	return &text
}

func kitMark(ctx context.Context, kit KitFiles, record *kitVersion) KitMark {
	const path = "stack/KIT-RELEASE.json"
	mark := KitMark{Release: record.Release, NotARelease: markText(record.NotARelease), ReleaseClaim: record.ReleaseClaim}
	data, err := kit.ReadKitFile(ctx, path)
	if errors.Is(err, fs.ErrNotExist) {
		mark.Unmarked = true
		return mark
	}
	var file kitReleaseFile
	if err == nil {
		err = json.Unmarshal(data, &file)
	}
	notRelease := func(text string) KitMark {
		mark.NotARelease, mark.ReleaseClaim = &text, ""
		return mark
	}
	inContent := markText(file.NotARelease)
	switch {
	case err != nil:
		return notRelease("the kit's release mark " + path + " cannot be read: " + err.Error())
	case inContent != nil:
		return notRelease(*inContent)
	case mark.NotARelease != nil:
		return mark
	case file.Release == nil || *file.Release == "" || *file.Release != record.Release:
		return notRelease("the kit's " + path + " and KIT-VERSION.json make no one release claim")
	}
	mark.ReleaseClaim = file.ReleaseClaim
	return mark
}

// KitRelease reads the installed kit's release mark; an error means KIT-VERSION.json cannot be read, so nothing is known.
func KitRelease(ctx context.Context, kit KitFiles) (KitMark, error) {
	record, err := readKitVersion(ctx, kit)
	if err != nil {
		return KitMark{}, err
	}
	return kitMark(ctx, kit, &record), nil
}

func readKitVersion(ctx context.Context, kit KitFiles) (kitVersion, error) {
	const path = "stack/KIT-VERSION.json"
	data, err := kit.ReadKitFile(ctx, path)
	if err != nil {
		return kitVersion{}, fmt.Errorf("read installed kit metadata %s: %w", path, err)
	}
	var record kitVersion
	if err := json.Unmarshal(data, &record); err != nil {
		return kitVersion{}, fmt.Errorf("decode installed kit metadata %s: %w", path, err)
	}
	var digest [32]byte
	if len(record.Content) != 2*len(digest) || record.Format == "" {
		return kitVersion{}, fmt.Errorf("%w in %s: expected format and content SHA-256", errInvalidKitVersion, path)
	}
	if _, err := hex.Decode(digest[:], []byte(record.Content)); err != nil {
		return kitVersion{}, fmt.Errorf("decode installed kit content SHA-256 in %s: %w", path, err)
	}
	return record, nil
}

func sourceOffer(ctx context.Context, kit KitFiles) json.RawMessage {
	data, err := kit.ReadKitFile(ctx, "stack/SOURCE-OFFER.json")
	if err != nil || !json.Valid(data) {
		return json.RawMessage("null")
	}
	var offer map[string]json.RawMessage
	if decodeErr := json.Unmarshal(data, &offer); decodeErr != nil || offer == nil {
		return data
	}
	where := jsonString(offer["where"], "")
	if where == "" || strings.Contains(where, "TODO") {
		encoded, _ := json.Marshal(sourceOfferFallback)
		offer["where"] = encoded
	}
	encoded, err := json.Marshal(offer)
	if err != nil {
		return data
	}
	return encoded
}

func rawString(s *string) *json.RawMessage {
	encoded, _ := json.Marshal(s)
	raw := json.RawMessage(encoded)
	return &raw
}

// pinPrefix returns at most n bytes of a pin, or nil when the pin is absent.
func pinPrefix(s string, n int) *string {
	if s == "" {
		return nil
	}
	s = s[:min(n, len(s))]
	return &s
}

func jsonString(raw json.RawMessage, fallback string) string {
	var value string
	if err := json.Unmarshal(raw, &value); err == nil && value != "" {
		return value
	}
	return fallback
}

func pin(raw *json.RawMessage, fallback string) string {
	if raw == nil {
		return fallback
	}
	return jsonString(*raw, fallback)
}

// release is the release number people compare with the download: 4.38.33.1, without the release train's name.
func release(info *versionInfo) string {
	switch {
	case info.Version != nil:
		return *info.Version
	case info.Release != nil:
		return *info.Release
	}
	return "?"
}

// licence prints the source offer of the kit's Darling fork in full: the archive, its whole sha256, what it is built from,
// where it is offered and the licences. This is the text GPL-3.0 section 6 asks to go with the binaries, beside the kit's LICENSE.
func licence(out io.Writer, info *versionInfo) error {
	var offer map[string]json.RawMessage
	_ = json.Unmarshal(info.SourceOffer, &offer) // Non-object source offers have no text fields.
	var text strings.Builder
	if len(offer) == 0 {
		fmt.Fprintf(&text, "frostline %s: this kit carries no source offer (stack/SOURCE-OFFER.json): ask whoever gave you this kit for the\n"+
			"source of its GPL-licensed parts.\n", release(info))
	} else {
		base := jsonString(offer["darling_base"], "")
		fmt.Fprintf(&text, "frostline %s runs a modified Darling (GPL-3.0, with APSL-2.0 parts). Its complete corresponding source:\n"+
			"  %s", release(info), jsonString(offer["tarball"], "?"))
		var size float64
		if json.Unmarshal(offer["bytes"], &size) == nil && size > 0 {
			fmt.Fprintf(&text, " (%.1f MB)", size/1e6)
		}
		fmt.Fprintf(&text, "\n  sha256 %s\n", jsonString(offer["sha256"], "?"))
		if base != "" {
			fmt.Fprintf(&text, "  Darling %s + series %s\n", base[:min(12, len(base))], jsonString(offer["series"], "?"))
		}
		fmt.Fprintf(&text, "  Where: %s\n", strings.TrimPrefix(jsonString(offer["where"], sourceOfferFallback), "source offer: "))
		if licences := jsonString(offer["licences"], ""); licences != "" {
			fmt.Fprintf(&text, "Licences: %s.\n", strings.TrimSuffix(licences, "."))
		}
	}
	text.WriteString("Licence texts: LICENSE and THIRD-PARTY-NOTICES in the kit.\n")
	_, err := io.WriteString(out, text.String())
	return err
}
