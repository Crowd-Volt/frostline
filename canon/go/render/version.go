// Package render writes public Frostline responses.
package render

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"
)

const sourceOfferFallback = "source offer: see LICENSE in the kit (or ask whoever gave you this kit)"

type kitVersion struct {
	Content string `json:"content_sha256"`
	Format  string `json:"format"`
	Release string `json:"release"`
}

var errInvalidKitVersion = errors.New("invalid installed kit metadata")

type versionInfo struct {
	Command     string           `json:"cmd"`
	Release     *string          `json:"release"`
	Version     *string          `json:"version"`
	Format      *json.RawMessage `json:"format,omitempty"`
	Recipe      *json.RawMessage `json:"recipe,omitempty"`
	KitContent  *json.RawMessage `json:"kit_content,omitempty"`
	SourceOffer json.RawMessage  `json:"source_offer"`
	OK          bool             `json:"ok"`
}

// KitFiles reads version metadata supplied by the installed kit.
type KitFiles interface {
	ReadKitFile(context.Context, string) ([]byte, error)
}

// VersionView is what a version call shows: the JSON object (every field, with or without Licence), or the short terminal
// lines, or with Licence the source offer of the kit's GPL-licensed parts.
type VersionView struct {
	JSON    bool
	Licence bool
}

// LicencePointer is the line that names where the source offer is, under the short terminal lines.
const LicencePointer = "Source and licences: frostline version --licence\n"

// Version renders the release and source offer from the installed kit.
func Version(ctx context.Context, out io.Writer, kit KitFiles, view VersionView) error {
	info := versionInfo{OK: true, Command: "version", SourceOffer: json.RawMessage("null")}
	record, err := readKitVersion(ctx, kit)
	if err != nil {
		return err
	}
	info.Version = &record.Format
	if match := regexp.MustCompile(`canon ?(\d+\.\d+(?:\.\d+){0,2})`).FindStringSubmatch(record.Release); match != nil {
		info.Version = &match[1]
		release := "canon " + match[1]
		info.Release = &release
	}
	info.Format = rawString(&record.Format)
	info.Recipe = rawString(pinPrefix(record.Content, 12))
	info.KitContent = info.Recipe
	info.SourceOffer = sourceOffer(ctx, kit)
	if view.JSON {
		encoder := json.NewEncoder(out)
		encoder.SetEscapeHTML(false)
		return encoder.Encode(&info)
	}
	if view.Licence {
		return licence(out, &info)
	}
	_, err = fmt.Fprintf(out, "frostline %s (kit %s)\n%s", release(&info), pin(info.KitContent, "-"), LicencePointer)
	return err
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
