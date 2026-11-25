package archtest

import (
	"go/ast"
	"go/token"
	"path"
	"strconv"
	"strings"
	"testing"
)

// Existing host-only callers are allowed to keep their access. New reads in
// production code go through a reviewed host helper or through guest.
func hostReadHelper(file, function string) bool {
	switch file + ":" + function {
	case "api/local/listen.go:SystemdListener",
		"api/local/peer.go:statusIdentity",
		"api/local/peer.go:inDeviceCgroup",
		"api/local/peer.go:taskIDs",
		"api/local/peer.go:sameMountNS",
		"api/local/peer.go:noNewPrivs",
		"api/local/policy.go:TrustedDir",
		"api/local/policy.go:loadPolicy",
		"api/local/policy.go:check",
		"api/local/policy.go:load",
		"adapters/hostfacts/control_linux.go:Dial",
		"adapters/hostfacts/control_linux.go:openControlDirectory",
		"adapters/hostfacts/control_linux.go:nativeSupervisor",
		"adapters/hostfacts/control_session_linux.go:ReadControlSession",
		"cmd/treecensus/main.go:run",                                  // offline tool: reads the recorded tree files the operator names, never a live guest path
		"adapters/hostfacts/url_routes_linux.go:readAppPlist",         // the installed app bundle's own Info.plist, owner and links checked
		"adapters/hostfacts/ref_frame_linux.go:refFrameDir",           // pins the host-recorded run directory
		"adapters/hostfacts/ref_frame_linux.go:LockRefInput",          // opens the host input lock
		"adapters/hostfacts/ref_frame_linux.go:readRefDoc",            // reads the host-owned frame
		"adapters/hostfacts/ref_frame_linux.go:writeRefDoc",           // replaces the host-owned frame atomically
		"adapters/hostfacts/observation_shot_linux.go:SaveScreenshot", // opens the configured host state root
		"adapters/hostfacts/observation_shot_linux.go:openShotDirectory",
		"adapters/hostfacts/observation_shot_linux.go:writeShot", // creates a file inside the pinned host run
		"adapters/hostfacts/hostfacts.go:groups",
		"adapters/hostfacts/hostfacts.go:passwd",
		"adapters/hostfacts/hostfacts.go:Owner",
		"adapters/sqlite/boot_linux.go:kernelBootID",
		"cmd/frostline-core/io_namespace_linux.go:checkCoreIONamespaces",
		"cmd/frostline-core/io_namespace_linux.go:checkCoreIOProcess",
		"cmd/frostline-core/record_cleanup.go:discard",
		"cmd/frostline-core/record_cleanup.go:sweepRecordings",
		"cmd/frostline-core/record_directory.go:openRecordDirectory",
		"cmd/frostline-core/record_directory.go:publishTake",
		"cmd/frostline-core/record_directory.go:recordingUsage",
		"cmd/frostline-core/record_directory.go:openRecordIdentity",
		"cmd/frostline-core/record_directory.go:cleanupArtifacts",
		"cmd/frostline-core/record_session.go:recordBootID",
		"cmd/frostline-core/record_session.go:recordDeviceSession",
		"cmd/frostline-core/main.go:readFirstLine",
		"cmd/frostline-core/output.go:sweepPrivateIO",
		"cmd/frostline-core/output.go:prepareGesture",
		"cmd/frostline-core/output.go:stageInput",
		"cmd/frostline-core/archive_budget.go:installedUsage",
		"cmd/frostline-core/archive_budget.go:accountAppDataUsage",
		"cmd/frostline-core/blob_store.go:findPart",
		"cmd/frostline-core/blob_store.go:lockAt",
		"cmd/frostline-core/blob_store.go:admit",
		"cmd/frostline-core/blob_store.go:syncDir",
		"cmd/frostline-core/blob_store.go:open",
		"cmd/frostline-core/blob_store.go:evict",
		"cmd/frostline-core/blob_store.go:usage",
		"cmd/frostline-core/blob_store.go:scanMember",
		"cmd/frostline-core/io_namespace_linux.go:inspectPinnedThread",
		"cmd/frostline-core/io_namespace_linux.go:inspectCoreIOProcess",
		"cmd/frostline-core/io_namespace_linux.go:fullIdentityMaps",
		"cmd/frostline-core/output.go:sendScreenshot",
		"cmd/frostline-core/observe_output.go:publishScreenshot", // creates a fixed file in the core-owned artifact directory
		"cli/serve/tokens.go:current",                            // serve reads the member's own private token directory
		"cli/serve/tokens.go:update",                             // serve rewrites the member's own token file under its lock
		"cli/callerio/input.go:OpenFile",                         // opens the caller's own input file
		"cli/callerio/output.go:openOutputRoot",                  // opens the caller's own output directory
		"cmd/frostline/device.go:sessionRecordDevice",            // reads the caller-owned session record
		"cmd/frostline/extension_linux.go:openExtension",         // opens the caller's extension file without following links
		"cmd/frostline/main.go:ReadKitFile",                      // reads fixed metadata names in the installed kit
		"cmd/frostline/routes.go:configuredKit",                  // reads installed host configuration
		"cmd/frostline/routes.go:serviceUser",                    // reads installed host configuration
		"cmd/frostline/routes.go:installedWrapper",               // reads installed host configuration
		"cmd/frostline/routes.go:kitEnvironment",                 // reads installed host configuration
		"adapters/hostfacts/status_kit_linux.go:readBounded",     // reads the installed kit's own files
		"adapters/hostfacts/status_kit_linux.go:ReadProfiles",    // lists the kit's device profiles
		"adapters/hostfacts/status_linux.go:readStatusRecord",    // host session and owner records, owner and mode checked
		"adapters/hostfacts/locales_linux.go:load",               // host: the system's compiled locale archive, read once
		"adapters/hostfacts/locales_linux.go:codeset",            // host: a compiled system locale's LC_CTYPE (its codeset)
		"adapters/hostfacts/runlogs_linux.go:open",               // the limit reader's one opener: openat2 beneath the pinned state, no links
		"api/mcp/journal.go:toolCall",                            // appends to the caller's own journal
		"api/mcp/tools.go:readLocal",                             // reads the caller's own file
		"cli/codemode/capabilities.go:readBounded",               // the installed kit's own files
		"cli/session/keeper.go:StartKeeper",                      // the caller's own session lock
		"cli/session/proc_linux.go:processStat",                  // a numeric /proc path of the caller's own process
		"cli/session/store.go:Read",                              // the caller's own session store
		"cli/session/store.go:Lock",
		"cli/session/store.go:write",
		"cli/session/store.go:List",
		"cmd/frostline/mcp.go:kitRelease",          // the installed kit's own files
		"cmd/frostline-core/blob_assemble.go:need", // the core-owned member blob store
		"cmd/frostline-core/blob_assemble.go:pinInputs",
		"cmd/frostline-core/blob_assemble.go:admitAssembly",
		"cmd/frostline-core/blob_assemble.go:createLocked", // creates and flocks the assembly file under the cache lock
		"cmd/schemagen/main.go:emit",                       // the generator reads its own source tree
		"cmd/schemagen/main.go:renderCodeMode",
		"cmd/schemagen/main.go:run",
		"parity/cmd/corpusdiff/main.go:read",
		"service/env.go:LoadEnvKeep",
		"service/reconcile.go:supervisorPID",
		"service/reconcile.go:Reconcile",
		"service/verbs.go:LoadManifest":
		return true
	default:
		return false
	}
}

func rawFileRead(pkg, name string) bool {
	switch pkg {
	case "os", "syscall", "golang.org/x/sys/unix", "io/fs", "io/ioutil":
		switch name {
		case "Open", "OpenFile", "Openat", "Openat2", "OpenRoot", "ReadFile", "ReadDir", "DirFS", "Readlink", "Pread":
			return true
		}
	case "path/filepath":
		return name == "Glob" || name == "Walk" || name == "WalkDir"
	}
	return false
}

func checkGuestReads(t *testing.T, files *token.FileSet, source string, f *ast.File) {
	t.Helper()
	if path.Dir(source) == "adapters/guest" || strings.HasSuffix(source, "_test.go") {
		return
	}
	pkgs := make(map[string]string)
	for _, i := range f.Imports {
		pkg, err := strconv.Unquote(i.Path.Value)
		if err != nil {
			continue
		}
		name := path.Base(pkg)
		if i.Name != nil {
			name = i.Name.Name
		}
		if name == "." && (rawFileRead(pkg, "ReadFile") || rawFileRead(pkg, "Openat") || rawFileRead(pkg, "Glob")) {
			t.Errorf("%s: filesystem dot imports bypass the guest read boundary", files.Position(i.Pos()))
		}
		pkgs[name] = pkg
	}
	for _, decl := range f.Decls {
		if fn, ok := decl.(*ast.FuncDecl); ok && hostReadHelper(source, fn.Name.Name) {
			continue
		}
		ast.Inspect(decl, func(n ast.Node) bool {
			s, ok := n.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			pkg, qualified := s.X.(*ast.Ident)
			if qualified && source == "api/https/identity.go" && pkgs[pkg.Name] == "os" && s.Sel.Name == "OpenRoot" {
				return true // HTTPS identity opens the core-owned key directory.
			}
			if qualified && rawFileRead(pkgs[pkg.Name], s.Sel.Name) {
				t.Errorf("%s: route filesystem reads through adapters/guest or an approved host path helper", files.Position(s.Pos()))
			}
			return true
		})
	}
}

func checkGuestMints(t *testing.T, files *token.FileSet, source string, f *ast.File) {
	t.Helper()
	if path.Dir(source) == "adapters/guest" || path.Dir(source) == "adapters/guest/validated" {
		return
	}
	for _, i := range f.Imports {
		if i.Path.Value != `"frostline/adapters/guest/validated"` {
			continue
		}
		name := "validated"
		if i.Name != nil {
			name = i.Name.Name
		}
		if name == "." {
			t.Errorf("%s: guest evidence types cannot use a dot import", files.Position(i.Pos()))
			return
		}
		ast.Inspect(f, func(n ast.Node) bool {
			s, ok := n.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			pkg, qualified := s.X.(*ast.Ident)
			if qualified && pkg.Name == name && strings.HasPrefix(s.Sel.Name, "Mint") {
				t.Errorf("%s: only adapters/guest may mint validated evidence", files.Position(s.Pos()))
			}
			return true
		})
	}
}
