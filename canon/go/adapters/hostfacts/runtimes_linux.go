package hostfacts

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"frostline/domain/lifecycle"
)

// runtimeDescriptorBytes caps one descriptor read (the kit's are a few KiB): a longer file is not read.
const runtimeDescriptorBytes = 1 << 20

// Runtimes implements the `up --runtime` read: the kit's runtimes and which this state derived.
func (l *Lifecycle) Runtimes() ([]lifecycle.Runtime, error) { return ReadRuntimes(l.Home, l.State) }

// runtimeDescriptorNames lists the kit's runtime descriptor files by the catalog's one file-name rule (runtime_descriptor.py
// DESCRIPTOR_GLOB, ios-*.json): names only, each read through readBounded.
func runtimeDescriptorNames(home string) ([]string, error) {
	names, err := filepath.Glob(filepath.Join(home, "stack", "runtimes", "ios-*.json"))
	if err != nil {
		return nil, fmt.Errorf("list the runtime descriptors: %w", err)
	}
	return names, nil
}

// ReadRuntimes lists the kit's runtime descriptors (stack/runtimes/ios-*.json, runtime_descriptor.py's catalog), default first, then
// by key, each marked derived when the state's machine.json holds this kit's launch inputs for it (frostline_derive.py: the
// default's at the top level, another's at runtimes[setup key] with the same kit recipe). The Python loader is the one that checks
// the catalog; this read only lists it, and the launch checks every pin again.
func ReadRuntimes(home, state string) ([]lifecycle.Runtime, error) {
	paths, err := runtimeDescriptorNames(home)
	if err != nil {
		return nil, err
	}
	machine, installer := readMachine(state), rootsInstaller(home, state, os.Geteuid())
	out := []lifecycle.Runtime{}
	for _, p := range paths {
		raw, err := readBounded(p, runtimeDescriptorBytes)
		if err != nil {
			continue
		}
		if rt, ok := runtimeRow(raw); ok {
			rt.Derived, rt.Tests = machine.derived(&rt)
			rt.Installer = installer
			out = append(out, rt)
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		if out[i].Default != out[j].Default {
			return out[i].Default
		}
		return out[i].Key < out[j].Key
	})
	return out, nil
}

// sharedState is the state folder of an account whose iOS files are the machine's one store (frostline_store.STATE_TARGET).
const sharedState = "/var/lib/frostline"

// rootsInstaller is the installer that sets an iOS up where only root writes the iOS files, else "": installer_command and beside_command of
// frostline_setup.py, which name the same command. PREFIX-kits/ID is this kit's own folder; PREFIX is the name that outlives an update.
func rootsInstaller(home, state string, uid int) string {
	if home == "" || uid == 0 || filepath.Clean(state) != sharedState {
		return ""
	}
	if prefix, ok := strings.CutSuffix(filepath.Dir(home), "-kits"); ok {
		home = prefix
	}
	return filepath.Join(home, "install", "install.sh")
}

func runtimeRow(raw []byte) (lifecycle.Runtime, bool) {
	var doc struct {
		Kind    string `json:"kind"`
		Key     string `json:"key"`
		Status  string `json:"status"`
		Runtime struct {
			Version  string `json:"version"`
			Build    string `json:"build"`
			CacheKey string `json:"cache_key"`
			Phones   struct {
				Only []string `json:"only"`
				Not  []string `json:"not"`
			} `json:"phones"`
		} `json:"runtime"`
		Default bool `json:"default"`
	}
	if json.Unmarshal(raw, &doc) != nil || doc.Kind != "frostline-runtime-descriptor" || doc.Key == "" || doc.Runtime.CacheKey == "" {
		return lifecycle.Runtime{}, false
	}
	return lifecycle.Runtime{Key: doc.Key, SetupKey: doc.Runtime.CacheKey, Version: doc.Runtime.Version, Build: doc.Runtime.Build,
		Status: doc.Status, Default: doc.Default, OnlyModels: doc.Runtime.Phones.Only, NotModels: doc.Runtime.Phones.Not}, true
}

// machineRecord is what ReadRuntimes reads of machine.json: the kit recipe the default was derived for and the other runtimes'.
type machineRecord struct {
	Runtimes map[string]machineInputs `json:"runtimes"`
	machineInputs
}

// machineInputs is one runtime's launch inputs: the kit they were derived for and the trees they are.
type machineInputs struct {
	Derived   map[string]json.RawMessage `json:"derived"`
	KitRecipe string                     `json:"kit_recipe_sha256"`
}

func readMachine(state string) machineRecord {
	var m machineRecord
	if raw, err := readBounded(filepath.Join(state, "machine.json"), 16<<20); err == nil {
		_ = json.Unmarshal(raw, &m) // unreadable: nothing derived
	}
	return m
}

// derived says whether rt's launch inputs are this kit's, and whether XCTest's files are among them.
func (m *machineRecord) derived(rt *lifecycle.Runtime) (here, tests bool) {
	in := m.machineInputs
	if !rt.Default {
		in = m.Runtimes[rt.SetupKey]
	}
	here = m.KitRecipe != "" && in.KitRecipe == m.KitRecipe
	_, tests = in.Derived["additions-xct"]
	return here, here && tests
}
