package callerio

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/private"
	"frostline/schema"
)

const deviceKey = "made-up-key-of-a-private-device-in-a-test"

func upPrivate(t *testing.T, file any) schema.RawArgs {
	t.Helper()
	raw, err := json.Marshal(file)
	if err != nil {
		t.Fatal(err)
	}
	return schema.RawArgs{"private": raw}
}

func TestDeviceKeyComesFromUpOrFromTheVariable(t *testing.T) {
	t.Parallel()
	home := t.TempDir()
	for name, text := range map[string]string{"named": deviceKey + "-1\n", "variable": deviceKey + "-2\n"} {
		if err := os.WriteFile(filepath.Join(home, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	env := func(name string) string {
		if name == private.KeyEnv {
			return filepath.Join(home, "variable")
		}
		return ""
	}
	none := func(string) string { return "" }
	for name, tc := range map[string]struct {
		verb string
		args schema.RawArgs
		env  func(string) string
		want string
	}{
		"up --private":                   {"up", upPrivate(t, "~/named"), none, deviceKey + "-1"},
		"up --private over the variable": {"up", upPrivate(t, filepath.Join(home, "named")), env, deviceKey + "-1"},
		"up with the variable":           {"up", schema.RawArgs{}, env, deviceKey + "-2"},
		"an ordinary up":                 {"up", upPrivate(t, nil), none, ""}, // as the front writes an option nobody gave
		"an ordinary up, variable":       {"up", upPrivate(t, nil), env, deviceKey + "-2"},
		"another command":                {"look", schema.RawArgs{}, env, deviceKey + "-2"},
		"state clear --private":          {"state clear", schema.RawArgs{"private": json.RawMessage("true")}, env, deviceKey + "-2"},
		"none":                           {"look", schema.RawArgs{}, none, ""},
	} {
		var said strings.Builder
		if got, err := DeviceKey(t.Context(), tc.verb, tc.args, home, tc.env, &said); err != nil || got != tc.want || said.String() != "" {
			t.Errorf("%s: the wrong key (%d characters), %v, says %q", name, len(got), err, said.String())
		}
	}
}

// A key others can read is refused where it is given to a device (`up --private`). In the variable it is told, and the command goes
// without a key: it may be for a device that needs none.
func TestDeviceKeyMustBeTheAccountsOwnFile(t *testing.T) {
	t.Parallel()
	home := t.TempDir()
	write := func(name, text string, mode os.FileMode) string {
		path := filepath.Join(home, name)
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chmod(path, mode); err != nil {
			t.Fatal(err)
		}
		return path
	}
	folder := filepath.Join(home, "folder")
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	for name, file := range map[string]string{
		"everybody reads it": write("open", deviceKey, 0o644), "the group reads it": write("group", deviceKey, 0o640),
		"another account's": "/etc/hostname", "a device": "/dev/null", "a folder": folder, "not there": filepath.Join(home, "gone"),
		"too short": write("short", deviceKey[:20], 0o600), "empty": write("empty", "", 0o600),
	} {
		var said strings.Builder
		if got, err := DeviceKey(t.Context(), "up", upPrivate(t, file), home, func(string) string { return "" }, &said); err == nil || got != "" ||
			!strings.HasPrefix(err.Error(), "--private: ") || strings.Contains(err.Error(), deviceKey[:16]) {
			t.Errorf("up --private, %s: %v", name, err)
		}
		got, err := DeviceKey(t.Context(), "look", schema.RawArgs{}, home, func(string) string { return file }, &said)
		if err != nil || got != "" || !strings.Contains(said.String(), private.KeyEnv) || !strings.Contains(said.String(), "goes without a key") ||
			strings.Contains(said.String(), deviceKey[:16]) {
			t.Errorf("the variable, %s: %v, says %q", name, err, said.String())
		}
	}
	for name, value := range map[string]any{"nothing": "", "no name": true, "a list": []string{"a"}} {
		if _, err := DeviceKey(t.Context(), "up", upPrivate(t, value), home, func(string) string { return "" }, &strings.Builder{}); err == nil {
			t.Errorf("up --private with %s went on", name)
		}
	}
}

// A command of this command's own (`frostline rn`'s, the two ends of a forward) reads the same file, whatever folder it runs in.
func TestAKeysFileGoesAlongToACommandOfItsOwn(t *testing.T) {
	t.Parallel()
	here, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	for file, want := range map[string]string{"": "", "my.key": filepath.Join(here, "my.key"), "/a/key": "/a/key", "~/key": "~/key"} {
		got := strings.Join(KeyEnviron(func(name string) string { return map[string]string{private.KeyEnv: file}[name] }), " ")
		if want != "" {
			want = private.KeyEnv + "=" + want
		}
		if got != want {
			t.Errorf("%q goes along as %q, want %q", file, got, want)
		}
	}
}
