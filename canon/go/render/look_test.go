package render_test

import (
	"strings"
	"testing"

	"frostline/render"
)

func TestLookTextIsTheScreensRealState(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct{ reply, want string }{
		"labels in columns, quoted": {
			`{"verdict":"ok","labels_total":3,"url_schemes":[],"labels":[
				{"x":201,"y":88,"role":"text","label":"Welcome back"},
				{"x":201,"y":320,"role":"field","label":"Email"},
				{"x":60.5,"y":470,"role":"button","label":"Say \"hi\"\nnow\u001b[2J"}],
				"labels_note":"Left out: 12 keyboard keys. Pass --raw to list them."}`,
			"Screen: 3 labels\n" +
				"  201,88    text    \"Welcome back\"\n" +
				"  201,320   field   \"Email\"\n" +
				"  60.5,470  button  \"Say \\\"hi\\\"\\nnow\\x1b[2J\"\n" +
				"  Left out: 12 keyboard keys. Pass --raw to list them.\n",
		},
		"no mark, and a no-break space stays a space": {
			`{"verdict":"ok","labels_total":1,"labels":[{"x":1,"y":2,"role":"text","label":"12\u00a0USD"}],
				"image_b64":"AA==","image_reason":"sparse-tree"}`,
			"Screen: 1 label\n  Inline image available with --json (the screen has few labels)\n  1,2  text  \"12\u00a0USD\"\n",
		},
		"blank": {
			`{"verdict":"blank","labels_total":0,"labels":[],"image_b64":"AA==","image_reason":"blank",
				"next":"frostline wait --still --timeout 20"}`,
			"The screen looks blank\n  Next:  frostline wait --still --timeout 20\n  Inline image available with --json\n",
		},
		"system alert": {
			`{"verdict":"ok","labels_total":1,"labels":[{"x":1,"y":2,"role":"button","label":"Allow"}],
				"system_alert":{"title":"t","message":"m","buttons":["Allow"],"serial":1},"image_b64":"AA==","image_reason":"system-alert"}`,
			"A system alert is showing\n  Inline image available with --json\n  1,2  button  \"Allow\"\n",
		},
		"a sheet of iOS's own": {
			`{"verdict":"ok","labels_total":1,"labels":[{"x":1,"y":2,"role":"text","label":"Face ID"}],"system_sheet":{"name":"Face ID","service":"s"},
				"next":"frostline device face-id match"}`,
			"Face ID asks, in a sheet of iOS's own above the app\n  Next:  frostline device face-id match\n  1,2  text  \"Face ID\"\n",
		},
		"unchanged": {
			`{"verdict":"unchanged","labels_total":0,"labels":[]}`,
			"Screen: 0 labels, unchanged since the last look\n",
		},
		"the tree was not read": {`{"verdict":"ok"}`, "Screen: labels not read\n"},
		"refs, a cut tree and URL routes": {
			`{"verdict":"ok","labels_total":9,"labels":[],"rows_total":1,
				"rows":[{"ref":"@e1","role":"button","label":"Go","c":[10,20]}],
				"tree_note":"The list is cut.","tree_next":"scroll it","url_schemes":["demo"],"fixture_routes":["demo://a"]}`,
			"Screen: 1 label\n  @e1 [button] \"Go\" (10,20)\n  The list is cut.\n  Next:  scroll it\n" +
				"  URL schemes  demo\n  Fixture  demo://a\n",
		},
	} {
		var page strings.Builder
		if err := render.Look(&page, []byte(tc.reply)); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if page.String() != tc.want {
			t.Errorf("%s:\n got %q\nwant %q", name, page.String(), tc.want)
		}
	}
}
