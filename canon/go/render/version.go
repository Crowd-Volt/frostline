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
	Command            string           `json:"cmd"`
	Release            *string          `json:"release"`
	Version            *string          `json:"version"`
	Format             *json.RawMessage `json:"format,omitempty"`
	Recipe             *json.RawMessage `json:"recipe,omitempty"`
	KitContent         *json.RawMessage `json:"kit_content,omitempty"`
	SourceOffer        json.RawMessage  `json:"source_offer"`
	OK                 bool             `json:"ok"`
	PrivateDeviceReads bool             `json:"private_device_reads"`
}

// KitFiles reads version metadata supplied by the installed kit.
type KitFiles interface {
	ReadKitFile(context.Context, string) ([]byte, error)
}

// Version renders the release and source offer from the installed kit.
func Version(ctx context.Context, out io.Writer, kit KitFiles, jsonOutput bool) error {
	info := versionInfo{OK: true, Command: "version", PrivateDeviceReads: true, SourceOffer: json.RawMessage("null")}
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
	if jsonOutput {
		encoder := json.NewEncoder(out)
		encoder.SetEscapeHTML(false)
		return encoder.Encode(&info)
	}
	return humanVersion(out, &info)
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

func humanVersion(out io.Writer, info *versionInfo) error {
	release := "?"
	if info.Release != nil {
		release = *info.Release
	} else if info.Version != nil {
		release = *info.Version
	}
	if _, err := fmt.Fprintf(out, "frostline %s (kit %s, recipe %s, format %s)\n", release,
		pin(info.KitContent, "-"), pin(info.Recipe, "-"), pin(info.Format, "?")); err != nil {
		return err
	}
	var offer map[string]json.RawMessage
	_ = json.Unmarshal(info.SourceOffer, &offer) // Non-object source offers have no text fields.
	if len(offer) == 0 {
		return nil
	}
	sha := jsonString(offer["sha256"], "?")
	base := jsonString(offer["darling_base"], "?")
	_, err := fmt.Fprintf(out, "Source: this kit runs a modified Darling (GPL-3.0, with APSL-2.0 parts). Its complete corresponding source:\n  %s\n  %s, sha256 %s (Darling %s + series %s)\n  Licences: LICENSE and THIRD-PARTY-NOTICES in this kit.\n",
		jsonString(offer["where"], "None"), jsonString(offer["tarball"], "None"), sha[:min(16, len(sha))], base[:min(12, len(base))], jsonString(offer["series"], "None"))
	return err
}
