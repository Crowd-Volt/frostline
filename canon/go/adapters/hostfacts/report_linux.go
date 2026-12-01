package hostfacts

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"

	"frostline/adapters/pyruntime"
	"frostline/ports"
)

// ReportFacts is `report`'s view of the host (ports.ReportHost): what the kit and the machine are, and the doctor's findings.
type ReportFacts struct {
	// Work makes the private folder the doctor writes in.
	Work ports.Workspace
	// Kit is the installed kit's folder, State the box's state folder.
	Kit, State string
	// Python runs the kit's own tools (the setup status and the doctor).
	Python string
}

var _ ports.ReportHost = (*ReportFacts)(nil)

const (
	factFileLimit = 1 << 20
)

// Facts reads the kit and host facts; what cannot be read is left out.
func (h *ReportFacts) Facts(ctx context.Context) ports.ReportFacts {
	kit, recipe := h.kit()
	return ports.ReportFacts{Kit: kit, Host: h.host(), Setup: h.setup(ctx), RecipeSHA: recipe}
}

func encodeFacts(v any) []byte {
	out, err := json.Marshal(v)
	if err != nil {
		return nil
	}
	return out
}

func (h *ReportFacts) kit() (doc []byte, recipeSHA string) {
	facts := map[string]any{"home": h.Kit, "mode": "installed", "state": h.State}
	stack := filepath.Join(h.Kit, "stack")
	if raw, err := readBounded(filepath.Join(stack, "core.json"), factFileLimit); err == nil {
		sum := sha256.Sum256(raw)
		recipeSHA = hex.EncodeToString(sum[:])
		facts["recipe_sha256"] = recipeSHA
		var core struct {
			Core struct {
				SHA string `json:"sha256"`
			} `json:"core"`
		}
		if json.Unmarshal(raw, &core) == nil && core.Core.SHA != "" {
			facts["core_sha256"] = core.Core.SHA
		}
	}
	if raw, err := readBounded(filepath.Join(h.Kit, "KIT-MANIFEST.sha256"), factFileLimit); err == nil {
		sum := sha256.Sum256(raw)
		facts["kit_manifest_sha256"] = hex.EncodeToString(sum[:])
	}
	if raw, err := readBounded(filepath.Join(stack, "receipt.json"), factFileLimit); err == nil {
		var receipt json.RawMessage
		if json.Unmarshal(raw, &receipt) == nil {
			facts["receipt"] = receipt
		}
	}
	return encodeFacts(facts), recipeSHA
}

func (h *ReportFacts) host() []byte {
	facts := map[string]any{}
	if raw, err := readBounded("/etc/os-release", factFileLimit); err == nil {
		release := map[string]string{}
		for _, line := range strings.Split(string(raw), "\n") {
			key, value, ok := strings.Cut(line, "=")
			if ok && !strings.HasPrefix(line, "#") && (key == "NAME" || key == "VERSION_ID" || key == "PRETTY_NAME" || key == "ID" || key == "ID_LIKE") {
				release[key] = strings.Trim(value, `"`)
			}
		}
		facts["os"] = release
	} else {
		facts["os"] = nil
	}
	for _, f := range [...]struct{ key, path string }{{"kernel", "/proc/sys/kernel/osrelease"}, {"hostname", "/proc/sys/kernel/hostname"},
		{"boot_id", "/proc/sys/kernel/random/boot_id"}} {
		facts[f.key] = nil
		if raw, err := readBounded(f.path, 4096); err == nil {
			if text := strings.TrimSpace(string(raw)); text != "" {
				facts[f.key] = text
			}
		}
	}
	facts["arch"] = runtime.GOARCH
	cpu := map[string]any{"count": runtime.NumCPU(), "model": nil}
	if raw, err := readBounded("/proc/cpuinfo", 4<<20); err == nil {
		seen := 0
		for _, line := range strings.Split(string(raw), "\n") {
			key, value, ok := strings.Cut(line, ":")
			switch {
			case strings.HasPrefix(line, "processor"):
				seen++
			case ok && strings.HasPrefix(strings.ToLower(line), "model name") && cpu["model"] == nil:
				cpu["model"] = strings.TrimSpace(value)
			case ok && strings.HasPrefix(key, "Hardware"):
				if _, has := cpu["hardware"]; !has {
					cpu["hardware"] = strings.TrimSpace(value)
				}
			}
		}
		if seen > 0 {
			cpu["count"] = seen
		}
	}
	facts["cpu"] = cpu
	facts["free_disk_gb"] = nil
	for _, probe := range [...]string{"/", h.State} {
		var st syscall.Statfs_t
		if probe != "" && syscall.Statfs(probe, &st) == nil {
			free := float64(st.Bavail) * float64(st.Bsize) / 1e9
			facts["free_disk_gb"] = float64(int(free*10+0.5)) / 10
			facts["disk_probe"] = probe
			break
		}
	}
	return encodeFacts(facts)
}

// setup is the kit's `setup --status --json`, or why it gave none.
func (h *ReportFacts) setup(ctx context.Context) []byte {
	return pyruntime.Tools{Kit: h.Kit, Python: h.Python}.SetupStatus(ctx)
}

// Doctor runs the kit's doctor over a run folder and returns the doctor.json it wrote.
func (h *ReportFacts) Doctor(ctx context.Context, run string) []byte {
	runDir := filepath.Join(h.State, "runs", run)
	if filepath.Base(runDir) != run || run == "" {
		return nil
	}
	return pyruntime.Tools{Kit: h.Kit, Python: h.Python, Work: h.Work}.Doctor(ctx, runDir)
}

// Stage keeps data in a private file that is already unlinked, and returns a read-only descriptor of it.
func (h *ReportFacts) Stage(data []byte) (*os.File, error) {
	staged, err := os.CreateTemp("", "frostline-report-")
	if err != nil {
		return nil, fmt.Errorf("create: %w", err)
	}
	defer func() { _ = os.Remove(staged.Name()) }()
	defer func() { _ = staged.Close() }()
	if _, err = staged.Write(data); err != nil {
		return nil, fmt.Errorf("write: %w", err)
	}
	fd, err := syscall.Open(staged.Name(), syscall.O_RDONLY|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0)
	if err != nil {
		return nil, fmt.Errorf("reopen: %w", err)
	}
	return os.NewFile(uintptr(fd), "report"), nil
}
