package codemode

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
)

const maxCoreRecordBytes = 4 << 20

// KitCapabilities reads the capabilities of the kit's recipe core: stack/core.json names the core record and its digest,
// and only a record whose digest matches counts. Any problem yields none, as frostline_config.core_capabilities does.
func KitCapabilities(kit string) []Capability {
	pointer, err := readBounded(filepath.Join(kit, "stack", "core.json"))
	if err != nil {
		return nil
	}
	// Keys match exactly, as Python's dict lookups do (encoding/json alone would also accept "Core" or "PATH").
	var recipe map[string]json.RawMessage
	var core map[string]json.RawMessage
	var path, sum string
	if json.Unmarshal(pointer, &recipe) != nil || json.Unmarshal(recipe["core"], &core) != nil ||
		json.Unmarshal(core["path"], &path) != nil || json.Unmarshal(core["sha256"], &sum) != nil || path == "" {
		return nil
	}
	record, err := readBounded(path)
	if err != nil {
		return nil
	}
	digest := sha256.Sum256(record)
	if hex.EncodeToString(digest[:]) != sum {
		return nil
	}
	var fields map[string]json.RawMessage
	var capabilities []Capability
	if json.Unmarshal(record, &fields) != nil {
		return nil
	}
	if raw, ok := fields["capabilities"]; ok && json.Unmarshal(raw, &capabilities) != nil {
		return nil
	}
	return capabilities
}

func readBounded(path string) ([]byte, error) {
	file, err := os.Open(path) // #nosec G304 -- kit files named by the installed kit's own recipe
	if err != nil {
		return nil, err
	}
	defer func() { _ = file.Close() }()
	data, err := io.ReadAll(io.LimitReader(file, maxCoreRecordBytes+1))
	if err != nil {
		return nil, err
	}
	if len(data) > maxCoreRecordBytes {
		return nil, errContract
	}
	return data, nil
}

var releasePattern = regexp.MustCompile(`canon(\d+\.\d+(?:\.\d+){0,2})`)

// KitRelease is frostline_config.kit_release's version number, or "dev".
func KitRelease(kit string) string {
	for _, source := range []string{"KIT-FILES.json", "core.json"} {
		data, err := os.ReadFile(filepath.Join(kit, "stack", source)) // #nosec G304 -- the installed kit's own files
		if err != nil {
			continue
		}
		var record map[string]json.RawMessage
		var release string
		if json.Unmarshal(data, &record) != nil || json.Unmarshal(record["release"], &release) != nil {
			continue
		}
		if match := releasePattern.FindStringSubmatch(release); match != nil {
			return match[1]
		}
	}
	return "dev"
}
