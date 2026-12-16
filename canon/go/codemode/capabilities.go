package codemode

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sync"
	"sync/atomic"
)

const maxCoreRecordBytes = 4 << 20

// KitCapabilities reads the capabilities of the kit's recipe core: stack/core.json names the core record and its digest,
// and only a record whose digest matches counts. Any problem yields none, as frostline_config.core_capabilities does.
func KitCapabilities(kit string) []Capability {
	pointerPath := filepath.Join(kit, "stack", "core.json")
	pointerStamp, pointerOK := fileStamp(pointerPath)
	if cached, ok := kitCapabilities.get(kit, pointerStamp); ok && pointerOK {
		return cached
	}
	capabilities, recordPath, recordStamp, recordOK := readKitCapabilities(pointerPath)
	if pointerOK && recordOK {
		kitCapabilities.set(kit, pointerStamp, recordPath, recordStamp, capabilities)
	}
	return capabilities
}

// kitCapabilities is the last kit's capabilities. Each run asks for them, and reading them is two files and a hash of the core
// record: a run of the same kit, whose two files are unchanged (fileStamp), reuses them.
var kitCapabilities = &capabilitiesCache{} //nolint:gochecknoglobals // one per process: a session runs one kit

// kitReads counts the kit reads (tests read it).
var kitReads atomic.Int64 //nolint:gochecknoglobals // a counter tests read

type capabilitiesCache struct {
	kit, pointer, record, recordPath string
	capabilities                     []Capability
	mu                               sync.Mutex
}

func (c *capabilitiesCache) get(kit, pointer string) ([]Capability, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.kit == "" || c.kit != kit || c.pointer != pointer {
		return nil, false
	}
	if record, ok := fileStamp(c.recordPath); !ok || record != c.record {
		return nil, false
	}
	return slices.Clone(c.capabilities), true
}

func (c *capabilitiesCache) set(kit, pointer, recordPath, record string, capabilities []Capability) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.kit, c.pointer, c.recordPath, c.record, c.capabilities = kit, pointer, recordPath, record, slices.Clone(capabilities)
}

// readKitCapabilities reads the capabilities from the kit's core.json at pointerPath, and names the core record it read with
// its stamp, taken before the read: a record rewritten during the read moves the stamp, so the cache is not kept.
func readKitCapabilities(pointerPath string) (capabilities []Capability, path, stamp string, stamped bool) {
	kitReads.Add(1)
	pointer, err := readBounded(pointerPath)
	if err != nil {
		return nil, "", "", false
	}
	// Keys match exactly, as Python's dict lookups do (encoding/json alone would also accept "Core" or "PATH").
	var recipe map[string]json.RawMessage
	var core map[string]json.RawMessage
	var sum string
	if json.Unmarshal(pointer, &recipe) != nil || json.Unmarshal(recipe["core"], &core) != nil ||
		json.Unmarshal(core["path"], &path) != nil || json.Unmarshal(core["sha256"], &sum) != nil || path == "" {
		return nil, "", "", false
	}
	stamp, stamped = fileStamp(path)
	record, err := readBounded(path)
	if err != nil {
		return nil, path, stamp, stamped
	}
	digest := sha256.Sum256(record)
	if hex.EncodeToString(digest[:]) != sum {
		return nil, path, stamp, stamped
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal(record, &fields) != nil {
		return nil, path, stamp, stamped
	}
	if raw, ok := fields["capabilities"]; ok && json.Unmarshal(raw, &capabilities) != nil {
		return nil, path, stamp, stamped
	}
	return capabilities, path, stamp, stamped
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
