package run

import (
	"bytes"
	"context"
	"encoding/base64"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
)

// pictureRun is one run that asks one look for its picture (pictureScript).
func pictureRun(t *testing.T, state string, shot []byte, token runjson.Object, environ ...string) runjson.Object {
	t.Helper()
	return pictureScript(t, "return d.look({image: true}).image_path ?? null", state, shot, token, environ...)
}

// pictureScript is one run whose looks answer shot, in state, for session, with environ.
func pictureScript(t *testing.T, script, state string, shot []byte, token runjson.Object, environ ...string) runjson.Object {
	t.Helper()
	goru := hdWorker(t)
	device := &mcpDevice{t: t, reply: func([]string) runjson.Object {
		return runjson.Object{"ok": true, "labels": []any{}, "path": "/box/look.png", "png_b64": base64.StdEncoding.EncodeToString(shot)}
	}}
	env := &Env{
		Take:      func(_ context.Context, prelude string) (*Worker, error) { return Start(goru, prelude) },
		DevicesUp: func() int { return 1 },
		Exec:      &Exec{Front: device.front, Base: environ},
		Checked:   NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { return []byte(`{"reply": {}}`), nil }),
		State:     state,
		Policy:    filepath.Join(state, "no-policy"),
		Session:   "picture-session",
	}
	return Run(context.Background(), env, &Request{Script: script, Lang: "js", Device: "d2", Timeout: 60,
		OutTokens: DefaultOutTokens, CaptureImages: true, Token: token})
}

// The agent can hand the picture it saw to the person it works for: the answer names a file that opens.
func TestAnAttachedPictureIsAFileThatOpens(t *testing.T) {
	state, shot := t.TempDir(), mcpPNG(t, 4, 4, []byte{230, 20, 60, 255})
	result := pictureRun(t, state, shot, nil)
	paths, _ := result["image_paths"].([]any)
	if result["ok"] != true || len(paths) != 1 {
		t.Fatalf("run %s", runjson.Encode(result))
	}
	path := runjson.Text(paths[0])
	if got := runjson.Text(result["stdout"]); got != path+"\n" && got != path {
		t.Fatalf("the look says %q, the run %q", got, path)
	}
	data, err := os.ReadFile(path) //nolint:gosec // the run's own folder
	if err != nil || !bytes.Equal(data, shot) {
		t.Fatalf("%s: %v", path, err)
	}
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("%v %v", info, err)
	}
}

// A walk through more pages than an answer carries keeps the picture of each: past the third it is only a file, up to a limit.
func TestAPictureThatIsNotAttachedIsAFileToo(t *testing.T) {
	state, shot := t.TempDir(), mcpPNG(t, 4, 4, []byte{230, 20, 60, 255})
	script := fmt.Sprintf(`const seen = [];
for (let i = 1; i <= %d; i++) { const r = d.look({image: true}), number = r.image_path?.split("-").pop();
  seen.push((r.image_attached ? "+" : "-") + (r.image_reason === undefined ? "shown" : r.image_reason.endsWith("in the file image_path") ? "file" : "neither")[0] + (number === i + ".png" ? "" : number ?? "0")); }
return seen.join(" ");`, maxRunPictureFiles+1) // few letters: the answer has the path of every picture too, and how long those are is the machine's
	result := pictureScript(t, script, state, shot, nil)
	paths, _ := result["image_paths"].([]any)
	images, _ := result["_images"].([]any)
	if result["ok"] != true || len(images) != maxRunImages || len(paths) != maxRunPictureFiles {
		t.Fatalf("%d attached, %d files: %s", len(images), len(paths), runjson.Encode(result))
	}
	var want []string
	for i, path := range paths {
		if data, err := os.ReadFile(runjson.Text(path)); err != nil || !bytes.Equal(data, shot) {
			t.Errorf("picture %d: %v", i, err)
		}
		said := "+s"
		if i >= maxRunImages {
			said = "-f"
		}
		want = append(want, said)
	}
	want = append(want, "-n0")
	if got := strings.TrimSpace(runjson.Text(result["stdout"])); got != strings.Join(want, " ") {
		t.Errorf("the looks say\n%s\nwant\n%s", got, strings.Join(want, " "))
	}
}

// What a private device draws is not left where every program of the account reads it, and a delegated run learns no path.
func TestNoPictureFileOfAPrivateDeviceOrForADelegatedRun(t *testing.T) {
	shot := mcpPNG(t, 4, 4, []byte{230, 20, 60, 255})
	for name, result := range map[string]runjson.Object{
		"private":   pictureRun(t, t.TempDir(), shot, nil, "FROSTLINE_DEVICE_KEY=/keys/one"),
		"delegated": pictureRun(t, t.TempDir(), shot, mcpToken([]any{"drive"}, "d2")),
	} {
		if images, _ := result["_images"].([]any); result["ok"] != true || len(images) != 1 || result["image_paths"] != nil {
			t.Errorf("%s: %s", name, runjson.Encode(result))
		}
	}
}

func TestASessionKeepsItsNewestPictures(t *testing.T) {
	folder := t.TempDir()
	now := time.Now()
	for i := range keptPictures + 3 {
		path := filepath.Join(folder, "r-"+strconv.Itoa(i)+".png")
		if err := os.WriteFile(path, nil, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chtimes(path, now, now.Add(time.Duration(i)*time.Second)); err != nil {
			t.Fatal(err)
		}
	}
	dropPictures(folder)
	left, err := os.ReadDir(folder)
	if err != nil || len(left) != keptPictures {
		t.Fatalf("%d left, %v", len(left), err)
	}
	for i := range 3 {
		if _, err := os.Stat(filepath.Join(folder, "r-"+strconv.Itoa(i)+".png")); !os.IsNotExist(err) {
			t.Errorf("picture %d, one of the oldest, is still there", i)
		}
	}
}
