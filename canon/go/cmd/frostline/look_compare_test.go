package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/cli/lookdiff"
)

// lookCompare runs argv against a fake core that answers one call per reply, in order.
func lookCompare(t *testing.T, argv []string, replies ...func(*wire.Conn, map[string]any) error) (int, string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), testHang)
	defer cancel()
	dir, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	listener, err := listenTestSocket(ctx, filepath.Join(dir, "core.sock"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	done := make(chan error, 1)
	go func() {
		for _, reply := range replies {
			if serveErr := serveTestCall(listener, func(conn *wire.Conn, call *wire.Call) error {
				args := map[string]any{}
				if decodeErr := json.Unmarshal(call.Args, &args); decodeErr != nil {
					return decodeErr
				}
				for _, own := range []string{"compare", "tolerance", "threshold", "mask", "mask_label", "diff_out"} {
					if args[own] != nil {
						return fmt.Errorf("%s reached the core: %s", own, call.Args)
					}
				}
				if call.Verb != "look" || call.Device != "d1" || len(call.FDs) != 0 {
					return fmt.Errorf("call %s on %q with %d files", call.Verb, call.Device, len(call.FDs))
				}
				return reply(conn, args)
			}); serveErr != nil {
				done <- serveErr
				return
			}
		}
		done <- nil
	}()
	var stdout, stderr bytes.Buffer
	app := frontend{legacy: func(string, []string) int { t.Error("unexpected legacy fallback"); return 125 }, stdout: &stdout, stderr: &stderr,
		getenv: func(string) string { return "" }, lookupEnv: func(string) (string, bool) { return "", false },
		client: local.Client{Socket: filepath.Join(dir, "core.sock")}}
	code := app.run(ctx, append([]string{"--device", "d1"}, argv...))
	select {
	case serveErr := <-done:
		if serveErr != nil {
			t.Fatal(serveErr)
		}
	case <-ctx.Done():
		t.Fatalf("fake core did not receive every call, status %d, stdout %s stderr %s", code, stdout.String(), stderr.String())
	}
	return code, stdout.String()
}

func comparePicture(w, h int, shade byte) []byte {
	return lookdiff.EncodePNG(w, h, bytes.Repeat([]byte{shade, shade, shade, 255}, w*h))
}

// sendPNG answers `look --out -`: the picture on stdout in parts, the receipt on stderr.
func sendPNG(png []byte, scale any) func(*wire.Conn, map[string]any) error {
	return func(conn *wire.Conn, args map[string]any) error {
		if args["out"] != "-" || args["scale"] != scale {
			return fmt.Errorf("screen call %v, want --out - at scale %v", args, scale)
		}
		for len(png) > 0 {
			n := min(len(png), 4096)
			if err := conn.Send(wire.Out{B64: png[:n]}); err != nil {
				return err
			}
			png = png[n:]
		}
		if err := conn.Send(wire.Err{B64: []byte(`{"ok":true,"cmd":"look","path":"-"}` + "\n")}); err != nil {
			return err
		}
		return conn.Send(wire.Exit{Code: 0})
	}
}

func TestLookCompareRunsInTheFront(t *testing.T) {
	path := filepath.Join(t.TempDir(), "base.png")
	if err := os.WriteFile(path, comparePicture(402, 874, 100), 0o600); err != nil {
		t.Fatal(err)
	}
	code, out := lookCompare(t, []string{"look", "--compare", path, "--json"}, sendPNG(comparePicture(402, 874, 100), nil))
	if code != 0 || !strings.Contains(out, `"ok":true`) || !strings.Contains(out, `"changed_pixels":0`) {
		t.Fatalf("exit %d, reply %q", code, out)
	}
	diff := filepath.Join(filepath.Dir(path), "diff.png")
	code, out = lookCompare(t, []string{"look", "--compare", path, "--mask-label", "Clock", "--diff-out", diff, "--json"},
		func(conn *wire.Conn, args map[string]any) error {
			if args["raw"] != true || args["out"] != nil {
				return fmt.Errorf("tree call %v, want --raw", args)
			}
			if err := conn.Send(wire.Out{B64: []byte(`{"ok":true,"nodes":[{"i":1,"p":-1,"label":"Clock","vis":true,"f":[0,0,10,10],"c":[5,5]}]}` + "\n")}); err != nil {
				return err
			}
			return conn.Send(wire.Exit{Code: 0})
		},
		sendPNG(comparePicture(402, 874, 101), nil))
	if code != 1 || !strings.Contains(out, `"error":"expectation"`) || !strings.Contains(out, `"changed_pixels":351248`) {
		t.Fatalf("exit %d, reply %q", code, out)
	}
	if _, err := os.Stat(diff); err != nil {
		t.Fatal(err)
	}
}

func TestLookCompareAsksForANativeScreen(t *testing.T) {
	path := filepath.Join(t.TempDir(), "base.png")
	if err := os.WriteFile(path, comparePicture(1206, 2622, 100), 0o600); err != nil {
		t.Fatal(err)
	}
	code, out := lookCompare(t, []string{"look", "--compare", path, "--json"}, sendPNG(comparePicture(1206, 2622, 100), "native"))
	if code != 0 || !strings.Contains(out, `"scale":"native"`) {
		t.Fatalf("exit %d, reply %q", code, out)
	}
}

func TestLookCompareKeepsTheCoresRefusal(t *testing.T) {
	path := filepath.Join(t.TempDir(), "base.png")
	if err := os.WriteFile(path, comparePicture(402, 874, 100), 0o600); err != nil {
		t.Fatal(err)
	}
	code, out := lookCompare(t, []string{"look", "--compare", path, "--json"}, func(conn *wire.Conn, _ map[string]any) error {
		err := conn.Send(wire.Out{B64: []byte(`{"ok":false,"error":"no-session","message":"no app","next":"frostline apps"}` + "\n")})
		return errors.Join(err, conn.Send(wire.Exit{Code: 3}))
	})
	if code != 3 || !strings.Contains(out, `"error":"no-session"`) || !strings.Contains(out, "no app") || !strings.Contains(out, "frostline apps") {
		t.Fatalf("exit %d, reply %q", code, out)
	}
}
