package callerio_test

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/schema"
)

func write(t *testing.T, path, body string, mode os.FileMode) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), mode); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
}

func staged(t *testing.T, stage string) map[string]os.FileMode {
	t.Helper()
	out := map[string]os.FileMode{}
	err := filepath.WalkDir(stage, func(path string, entry os.DirEntry, err error) error {
		if err != nil || path == stage {
			return err
		}
		info, infoErr := entry.Info()
		if infoErr != nil {
			return infoErr
		}
		rel, _ := filepath.Rel(stage, path)
		out[rel] = info.Mode()
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func TestAFlowAloneBringsOnlyItself(t *testing.T) {
	dir := t.TempDir()
	write(t, filepath.Join(dir, "login.yaml"), "appId: x\n---\n- back\n", 0o600)
	write(t, filepath.Join(dir, "secret.env"), "TOKEN=1", 0o600)
	stage, root, rel, err := callerio.StageFlowTree(t.Context(), filepath.Join(dir, "login.yaml"), "", "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	if root != dir || rel != "login.yaml" {
		t.Errorf("root %q rel %q", root, rel)
	}
	if got := staged(t, stage); len(got) != 1 || got["login.yaml"].Perm() != 0o644 {
		t.Errorf("staged %v: a flow that runs no other flow brings no neighbours, and its own file is readable by the engine", got)
	}
}

func TestAMaestroFolderTravelsWithoutSecretsLinksOrBuilds(t *testing.T) {
	dir := t.TempDir()
	tree := filepath.Join(dir, ".maestro")
	write(t, filepath.Join(tree, "flows", "login.yaml"), "- runFlow: ../common/open.yaml\n", 0o644)
	write(t, filepath.Join(tree, "common", "open.yaml"), "- launchApp\n", 0o640)
	write(t, filepath.Join(tree, "common", "run.sh"), "#!/bin/sh\n", 0o755)
	write(t, filepath.Join(tree, "common", "token.env"), "TOKEN=1", 0o600)
	write(t, filepath.Join(tree, ".git", "config"), "x", 0o644)
	write(t, filepath.Join(tree, "Build.app", "Info.plist"), "x", 0o644)
	if err := os.Symlink("/etc/passwd", filepath.Join(tree, "common", "link.yaml")); err != nil {
		t.Fatal(err)
	}
	stage, root, rel, err := callerio.StageFlowTree(t.Context(), filepath.Join(tree, "flows", "login.yaml"), "", "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	if root != tree || rel != filepath.Join("flows", "login.yaml") {
		t.Errorf("root %q rel %q", root, rel)
	}
	got := staged(t, stage)
	for name, perm := range map[string]os.FileMode{"flows/login.yaml": 0o644, "common/open.yaml": 0o644, "common/run.sh": 0o755} {
		if got[name].Perm() != perm {
			t.Errorf("%s: %v (staged %v)", name, got[name], got)
		}
	}
	for _, left := range []string{"common/token.env", ".git", "Build.app", "common/link.yaml"} {
		if _, there := got[left]; there {
			t.Errorf("%s was sent", left)
		}
	}
}

func TestAFlowThatRunsOthersBringsItsFolderUnlessThatIsHome(t *testing.T) {
	dir := t.TempDir()
	write(t, filepath.Join(dir, "main.yaml"), "- runFlow: part.yaml\n", 0o644)
	write(t, filepath.Join(dir, "part.yaml"), "- back\n", 0o644)
	stage, root, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(dir, "main.yaml"), "", "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	if _, there := staged(t, stage)["part.yaml"]; !there || root != dir {
		t.Errorf("the folder of a flow that runs another did not travel: %q %v", root, staged(t, stage))
	}
	_ = os.RemoveAll(stage)
	for name, flow := range map[string]string{"again.yaml": "- retry: {file: part.yaml}\n", "picture.yaml": "- addMedia: [part.yaml]\n", "script.yaml": "- runScript: part.yaml\n", "saved.yaml": "- assertScreenshot: part.yaml\n"} {
		write(t, filepath.Join(dir, name), flow, 0o644)
		stage, _, _, err = callerio.StageFlowTree(t.Context(), filepath.Join(dir, name), "", "/home/nobody")
		if err != nil {
			t.Fatal(err)
		}
		if _, there := staged(t, stage)["part.yaml"]; !there {
			t.Errorf("%s: the file it opens did not travel: %v", name, staged(t, stage))
		}
		_ = os.RemoveAll(stage)
	}
	// A flow directly in the home folder, or in a folder that holds it, never takes the folder: it would send the whole home.
	stage, root, _, err = callerio.StageFlowTree(t.Context(), filepath.Join(dir, "main.yaml"), "", dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	if got := staged(t, stage); len(got) != 1 || root != dir {
		t.Errorf("home was copied: %v", got)
	}
}

func TestAFlowFileMustBeSmallAndPlain(t *testing.T) {
	dir := t.TempDir()
	write(t, filepath.Join(dir, "big.yaml"), strings.Repeat("a", 1<<20+1), 0o644)
	if _, _, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(dir, "big.yaml"), "", ""); err == nil {
		t.Error("a flow over 1 MiB was staged")
	}
	write(t, filepath.Join(dir, "real.yaml"), "- back\n", 0o644)
	if err := os.Symlink(filepath.Join(dir, "real.yaml"), filepath.Join(dir, "link.yaml")); err != nil {
		t.Fatal(err)
	}
	if _, _, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(dir, "link.yaml"), "", ""); err == nil {
		t.Error("a link was taken as the flow")
	}
	if _, _, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(dir, "missing.yaml"), "", ""); err == nil {
		t.Error("a missing flow was staged")
	}
}

func TestPrepareSendsTheFlowFolderAndNamesWhereItWasSentFrom(t *testing.T) {
	// the leftovers check below globs the temp folder: this test's own, so a concurrent run of the package (the gate's plain
	// and -race passes share one TMPDIR) is never read as its leftover (12-16: 2 of 4 gate runs red)
	t.Setenv("TMPDIR", t.TempDir())
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	t.Chdir(dir)
	write(t, filepath.Join(dir, "flows", "login.yaml"), "- runFlow: part.yaml\n", 0o644)
	write(t, filepath.Join(dir, "flows", "part.yaml"), "- back\n", 0o644)
	for name, tc := range map[string]struct {
		extra       map[string]string
		wantFailure bool
	}{
		"plain":   {wantFailure: true},
		"output":  {extra: map[string]string{"output": filepath.Join(dir, "out")}},
		"dry run": {extra: map[string]string{"dry_run": "true"}},
	} {
		t.Run(name, func(t *testing.T) {
			args := schema.RawArgs{"file": json.RawMessage(`"flows/login.yaml"`)}
			for k, v := range tc.extra {
				if v == "true" {
					args[k] = json.RawMessage(v)
				} else {
					args[k], _ = json.Marshal(v)
				}
			}
			transfer, prepErr := callerio.Prepare(t.Context(), cat.Parser("test flow"), args, dir, false)
			if prepErr != nil {
				t.Fatal(prepErr)
			}
			if len(transfer.Specs) != 1 || transfer.Specs[0] != (wire.FDSpec{Name: "file", Kind: wire.FDInDir}) || len(transfer.Files) != 1 {
				t.Fatalf("slots %+v", transfer.Specs)
			}
			var file, root string
			_ = json.Unmarshal(args["file"], &file)
			_ = json.Unmarshal(args["flow_root"], &root)
			resolved, _ := filepath.EvalSymlinks(dir)
			if file != filepath.Join(resolved, "flows", "login.yaml") && file != filepath.Join(dir, "flows", "login.yaml") || !strings.HasSuffix(root, "flows") {
				t.Errorf("file %q root %q", file, root)
			}
			var names []string
			reader := tar.NewReader(transfer.Files[0])
			for {
				head, nextErr := reader.Next()
				if errors.Is(nextErr, io.EOF) {
					break
				}
				if nextErr != nil {
					t.Fatal(nextErr)
				}
				names = append(names, head.Name)
			}
			slices.Sort(names)
			if !slices.Equal(names, []string{"login.yaml", "part.yaml"}) {
				t.Errorf("archive holds %v", names)
			}
			picture := string(args["failure_as"])
			if tc.wantFailure != (picture != "") || tc.wantFailure && !strings.Contains(picture, "flow-failure-") {
				t.Errorf("failure picture %q, want one: %t", picture, tc.wantFailure)
			}
			stage := ""
			transfer.Close()
			_ = stage
			if leftovers, _ := filepath.Glob(filepath.Join(os.TempDir(), "frostline-flow-*")); len(leftovers) != 0 {
				t.Errorf("staged copies left behind: %v", leftovers)
			}
		})
	}
}

func TestPrepareRefusesAFlowThatIsNotYAML(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	write(t, filepath.Join(dir, "notes.txt"), "x", 0o644)
	args := schema.RawArgs{"file": json.RawMessage(`"` + filepath.Join(dir, "notes.txt") + `"`)}
	if _, err = callerio.Prepare(t.Context(), cat.Parser("test flow"), args, dir, false); err == nil || !strings.Contains(err.Error(), ".yaml or .yml") {
		t.Errorf("error %v", err)
	}
}

func TestTheStagedFolderIsPrivateToTheCaller(t *testing.T) {
	dir := t.TempDir()
	write(t, filepath.Join(dir, "login.yaml"), "appId: x\n---\n- back\n", 0o600)
	stage, _, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(dir, "login.yaml"), "", "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	st, statErr := os.Stat(stage)
	if statErr != nil {
		t.Fatal(statErr)
	}
	if st.Mode().Perm() != 0o700 {
		t.Errorf("the staged folder is %v: another account on this machine could read the flow while it runs", st.Mode().Perm())
	}
}

func TestAMaestroFolderLinkedToHomeBringsNothing(t *testing.T) {
	home := t.TempDir()
	write(t, filepath.Join(home, "notes.txt"), "private", 0o644)
	work := t.TempDir()
	if err := os.Symlink(home, filepath.Join(work, ".maestro")); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(home, "login.yaml"), "- back\n", 0o644)
	if stage, _, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(work, ".maestro", "login.yaml"), "", home); err == nil {
		_ = os.RemoveAll(stage)
		t.Error("a .maestro that is the home folder was staged")
	}
}

// ci-proof-01 F6: DemoApp's e2e/deep-link-routing.yaml runs `runFlow: ../visual/_common/sign-in.yaml`, as Maestro allows. A flow
// brings only its own folder, so the engine refused the include as outside it; the suite root (`test flow DIR` passes it as
// --flow-root) brings the whole suite.
func TestANamedRootBringsTheWholeSuite(t *testing.T) {
	suite := filepath.Join(t.TempDir(), "flows")
	write(t, filepath.Join(suite, "e2e", "deep.yaml"), "appId: x\n---\n- runFlow: ../visual/_common/sign-in.yaml\n", 0o644)
	write(t, filepath.Join(suite, "visual", "_common", "sign-in.yaml"), "appId: x\n---\n- back\n", 0o644)
	write(t, filepath.Join(suite, "visual", "_common", "token.env"), "TOKEN=1", 0o600)
	target := filepath.Join(suite, "e2e", "deep.yaml")
	stage, root, _, err := callerio.StageFlowTree(t.Context(), target, "", "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := staged(t, stage)[filepath.Join("visual", "_common", "sign-in.yaml")]; ok || root != filepath.Join(suite, "e2e") {
		t.Fatalf("without a named root the flow brought %v from %s", staged(t, stage), root)
	}
	_ = os.RemoveAll(stage)
	stage, root, rel, err := callerio.StageFlowTree(t.Context(), target, suite, "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	files := staged(t, stage)
	if _, ok := files[filepath.Join("visual", "_common", "sign-in.yaml")]; !ok || root != suite || rel != filepath.Join("e2e", "deep.yaml") {
		t.Fatalf("staged %v root %s rel %s", files, root, rel)
	}
	if _, ok := files[filepath.Join("visual", "_common", "token.env")]; ok {
		t.Error("a file only its owner can read was staged")
	}
}

// The named root is checked as the flow's own folder is: it must hold the flow (also through links), and it is never the
// filesystem root, the home folder or a folder that holds it, or a shared temporary folder.
func TestANamedRootThatIsTooWideOrMissesTheFlowIsRefused(t *testing.T) {
	work := t.TempDir()
	home := filepath.Join(work, "home")
	write(t, filepath.Join(home, "notes.txt"), "private", 0o644)
	suite := filepath.Join(work, "suite")
	write(t, filepath.Join(suite, "login.yaml"), "appId: x\n---\n- back\n", 0o644)
	other := filepath.Join(work, "other")
	write(t, filepath.Join(other, "elsewhere.yaml"), "appId: x\n---\n- back\n", 0o644)
	if err := os.Symlink(other, filepath.Join(suite, "linked")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(home, filepath.Join(work, "to-home")); err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(home, "app", "flow.yaml"), "appId: x\n---\n- back\n", 0o644)
	for name, c := range map[string]struct{ target, root string }{
		"flow outside the root":     {filepath.Join(other, "elsewhere.yaml"), suite},
		"flow through a link out":   {filepath.Join(suite, "linked", "elsewhere.yaml"), suite},
		"root is home":              {filepath.Join(home, "app", "flow.yaml"), home},
		"root holds home":           {filepath.Join(home, "app", "flow.yaml"), work},
		"root is a link to home":    {filepath.Join(work, "to-home", "app", "flow.yaml"), filepath.Join(work, "to-home")},
		"root is the shared /tmp":   {filepath.Join(suite, "login.yaml"), "/tmp"},
		"root is the filesystem":    {filepath.Join(suite, "login.yaml"), "/"},
		"root is not a folder":      {filepath.Join(suite, "login.yaml"), filepath.Join(suite, "login.yaml")},
		"root does not exist":       {filepath.Join(suite, "login.yaml"), filepath.Join(work, "missing")},
		"relative escape of a root": {filepath.Join(suite, "..", "other", "elsewhere.yaml"), suite},
	} {
		if stage, _, _, err := callerio.StageFlowTree(t.Context(), c.target, c.root, home); err == nil {
			_ = os.RemoveAll(stage)
			t.Errorf("%s: staged %s from %s", name, c.target, c.root)
		}
	}
}

// REVIEW (independent security read of F6): home reached through a link, an empty HOME, a system folder, and a shared folder
// inside the root.
func TestANamedRootChecksHomeByItsRealPathAndLeavesSharedFoldersOut(t *testing.T) {
	work, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	realHome := filepath.Join(work, "data", "me")
	write(t, filepath.Join(realHome, ".bashrc"), "private", 0o644)
	write(t, filepath.Join(realHome, "app", "f.yaml"), "appId: x\n---\n- back\n", 0o644)
	if err = os.Symlink(filepath.Join(work, "data"), filepath.Join(work, "home")); err != nil {
		t.Fatal(err)
	}
	linkedHome := filepath.Join(work, "home", "me")
	for name, c := range map[string]struct{ root, home string }{
		"home by its real path":     {realHome, linkedHome},
		"a parent by its real path": {filepath.Join(work, "data"), linkedHome},
		"an untidy HOME":            {realHome, filepath.Join(work, "data") + "//me/"},
		"an empty HOME":             {filepath.Join(realHome, "app"), ""},
	} {
		if stage, _, _, stageErr := callerio.StageFlowTree(t.Context(), filepath.Join(realHome, "app", "f.yaml"), c.root, c.home); stageErr == nil {
			_ = os.RemoveAll(stage)
			t.Errorf("%s: staged %s", name, c.root)
		}
	}
	if _, _, _, err = callerio.StageFlowTree(t.Context(), filepath.Join(realHome, "app", "f.yaml"), "/usr", "/home/nobody"); err == nil ||
		!strings.Contains(err.Error(), "shared temporary folder") {
		t.Errorf("a system folder as the root: %v", err)
	}
	suite := filepath.Join(work, "suite")
	write(t, filepath.Join(suite, "f.yaml"), "appId: x\n---\n- back\n", 0o644)
	write(t, filepath.Join(suite, "drop", "planted.yaml"), "- back\n", 0o644)
	if err = os.Chmod(filepath.Join(suite, "drop"), 0o1777); err != nil { //nolint:gosec // the shared folder under test
		t.Fatal(err)
	}
	stage, _, _, err := callerio.StageFlowTree(t.Context(), filepath.Join(suite, "f.yaml"), suite, "/home/nobody")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	if _, ok := staged(t, stage)[filepath.Join("drop", "planted.yaml")]; ok {
		t.Error("a folder every account writes was brought along")
	}
}
