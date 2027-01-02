package observeverbs

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// sharpFreeze is a phone that stands still, its runner answering each step with a picture at the scale of the command; the frames
// in lacks have none. commands are what it was sent.
func sharpFreeze(scales string, lacks ...int) (f *fakeFrame, commands *[]string) {
	f, commands = newFakeFrame(), &[]string{}
	f.put("frostline-frame-step-frz1.status", `{"id":"frz1","state":"frozen","interactive":true,"step":-1`+scales+`}`)
	f.runner = func(f *fakeFrame) {
		body, ok := f.files["frostline-frame-step-frz1.cmd"]
		if !ok {
			return
		}
		delete(f.files, "frostline-frame-step-frz1.cmd")
		cmd := ports.ParseClockDoc(body)
		*commands = append(*commands, fmt.Sprintf("%s scale=%s", cmd.Str("op"), cmd.Get("scale")))
		var n int
		_ = json.Unmarshal(cmd.Get("n"), &n)
		var frames, rows []string
		for k := range n {
			rows = append(rows, fmt.Sprintf(`{"k":%d}`, k))
			made := `"saved":true,"scale":3`
			for _, lack := range lacks {
				if lack == k {
					made = `"unsaved":"DisplayHost did not answer"`
				}
			}
			if strings.HasPrefix(made, `"saved"`) {
				f.pngs[fmt.Sprintf("frz1/%d", k)] = []byte("\x89PNG")
			}
			frames = append(frames, fmt.Sprintf(`{"index":%d,"presented":true,"exact":true,"changed":true,"wall_ms":10,%s}`, k, made))
		}
		f.put("frostline-frame-step-frz1.jsonl", strings.Join(rows, "\n")+"\n")
		f.put("frostline-frame-step-frz1.step-"+cmd.Str("seq")+".json", fmt.Sprintf(
			`{"ok":true,"index":%d,"changed":true,"expected":%d,"presented":%d,"exact":%d,"frame_exact":true,"frames":[%s]}`, n-1, n, n, n, strings.Join(frames, ",")))
	}
	return f, commands
}

const sharpRunner = `,"scales":[1,2,3]`

func TestFrameStepAsksForTheScaleAndKeepsEachFramesFacts(t *testing.T) {
	t.Parallel()
	for arg, want := range map[string]string{`"native"`: "step scale=0", `"3"`: "step scale=3", `"2"`: "step scale=2", `"1"`: "step scale=null"} {
		f, commands := sharpFreeze(sharpRunner)
		code, got, files := f.serve(t, &mediaCase{}, `{"action":"step","n":2,"out":"film","scale":`+arg+`}`)
		if code != 0 || len(*commands) != 1 || (*commands)[0] != want {
			t.Errorf("--scale %s: sent %q, exit %d, %v", arg, *commands, code, got)
		}
		if arg == `"1"` {
			continue
		}
		var frames []map[string]any
		if err := json.Unmarshal(got["frames"], &frames); err != nil || len(frames) != 2 || frames[1]["png"] != "film/000001.png" || frames[1]["scale"] != 3.0 ||
			frames[1]["changed"] != true || frames[1]["exact"] != true || frames[1]["presented"] != true || string(got["scale"]) != "3" || got["flags"] != nil || len(files) != 1 {
			t.Errorf("--scale %s: %s", arg, got["frames"])
		}
	}
}

func TestFrameStepNamesTheFramesWithoutAPicture(t *testing.T) {
	t.Parallel()
	f, _ := sharpFreeze(sharpRunner, 1)
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"step","n":3,"out":"film","scale":"native"}`)
	var frames []map[string]any
	_ = json.Unmarshal(got["frames"], &frames)
	if code != 0 || !strings.Contains(string(got["flags"]), "NO picture of 1 of 3 frames (frames 1): DisplayHost did not answer") ||
		len(frames) != 3 || frames[1]["png"] != nil || frames[2]["png"] == nil {
		t.Errorf("a frame without a picture: exit %d, %v", code, got)
	}
}

func TestAPhoneOfAnOlderKitRefusesASharpStepAndStepsNothing(t *testing.T) {
	t.Parallel()
	f, commands := sharpFreeze("")
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"step","n":3,"scale":"native"}`)
	if code != 12 || text(t, got["error"]) != "unsupported" || !strings.Contains(text(t, got["message"]), "older Frostline") || len(*commands) != 0 {
		t.Errorf("an older runner: exit %d, sent %q, %v", code, *commands, got)
	}
	if code, got, _ = f.serve(t, &mediaCase{}, `{"action":"step","n":1}`); code != 0 || (*commands)[0] != "step scale=null" {
		t.Errorf("its own frames still come: exit %d, %v", code, got)
	}
}

// frameWords are the arguments of a frame call as the server decodes them.
func frameWords(t *testing.T, args string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "frame")([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	return decoded
}

func TestAScaleBelongsToAStep(t *testing.T) {
	t.Parallel()
	for _, action := range []string{"freeze", "resume", "status"} {
		if f := frameUsage(frameWords(t, fmt.Sprintf(`{"action":%q,"scale":"native"}`, action))); f == nil || !strings.Contains(f.Message, "--scale is for frame step") {
			t.Errorf("%s: %v", action, f)
		}
	}
	if f := frameUsage(frameWords(t, `{"action":"step","scale":"native"}`)); f != nil {
		t.Errorf("a step: %v", f)
	}
}
