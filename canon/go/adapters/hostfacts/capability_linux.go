package hostfacts

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"frostline/domain/capability"
	"frostline/domain/nextstep"
)

// shaderTools are the LLVM 19 tools the kit's Metal shader compiler (flmslc) runs: runtime/indium-metal/msl/flmsl_service.TOOLS.
var shaderTools = []string{"clang-19", "opt-19", "llvm-link-19", "llvm-as-19"} //nolint:gochecknoglobals // a fixed list

// BoxFacts implements ports.LifecycleHost: the box facts the capability check needs, read now. Each read is a file or a PATH
// lookup, so `up --requires` pays no more than a few stats.
func (l *Lifecycle) BoxFacts() capability.Box {
	return capability.Box{capability.FactXCTest: xctestFiles(l.State), capability.FactShaderTools: shaderToolsFact(exec.LookPath)}
}

// xctestFiles says whether `setup --derive` put the user's XCTest files in this state (machine.json derived.additions-xct, as
// `test xctest` checks before it runs).
func xctestFiles(state string) capability.Fact {
	data, err := os.ReadFile(filepath.Join(state, "machine.json")) //nolint:gosec // host: the state folder's own record, named by the core's configuration
	if os.IsNotExist(err) {
		return capability.Fact{Known: true, Saw: "this box is not set up yet", Step: nextstep.Frostline("doctor").Hint("it says what to set up")}
	}
	if err != nil {
		return capability.Fact{Saw: "machine.json could not be read"}
	}
	var machine struct {
		Derived map[string]json.RawMessage `json:"derived"`
	}
	if json.Unmarshal(data, &machine) != nil {
		return capability.Fact{Saw: "machine.json is not as expected"}
	}
	if _, ok := machine.Derived["additions-xct"]; ok {
		return capability.Fact{Known: true, OK: true}
	}
	return capability.Fact{Known: true, Saw: "this box has no XCTest files: they come from your Mac, never in the kit",
		Step: nextstep.Words("run the kit's installer again as root with --yes and --xctest-platform, the path of an Xcode.app copied from a Mac (Xcode 26.6 or later)")}
}

// shaderToolsFact says whether the shader compiler's tools are on PATH; look is exec.LookPath.
func shaderToolsFact(look func(string) (string, error)) capability.Fact {
	var missing []string
	for _, tool := range shaderTools {
		if _, err := look(tool); err != nil {
			missing = append(missing, tool)
		}
	}
	if len(missing) == 0 {
		return capability.Fact{Known: true, OK: true}
	}
	return capability.Fact{Known: true, Saw: "not installed: " + strings.Join(missing, ", ") + " (such apps come up but draw blank)",
		Step: nextstep.Program("sudo", "apt", "install", "clang-19", "llvm-19", "llvm-19-dev")}
}
