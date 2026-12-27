package guest

import (
	"errors"
	"strings"
	"testing"

	"frostline/domain/observe"
)

func TestValidateHostedKeepsGoodNodesAndRefusesBadReplies(t *testing.T) {
	good := `{"status":"ok","run_ms":4.5,"windows":[{"f":[0,0,402,874],"ctx":5}],"nodes":[{"i":0,"p":-1,"label":"Copy"},"junk",{"i":2,"p":0,"c":[1]}]}`
	tree, err := ValidateHosted([]byte(good), 77, "ShareSheet")
	if err != nil || len(tree.Nodes) != 1 || tree.PID != 77 || tree.Process != "ShareSheet" || len(tree.Windows) != 1 || *tree.RunMS != 4.5 {
		t.Fatalf("%+v %v", tree, err)
	}
	for name, bad := range map[string]string{
		"status":    `{"status":"busy","nodes":[{"i":0}]}`,
		"all junk":  `{"status":"ok","nodes":["x"]}`,
		"duplicate": `{"status":"ok","status":"ok","nodes":[{"i":0}]}`,
		"utf8":      "{\"status\":\"ok\",\"nodes\":[{\"label\":\"\xff\"}]}",
		"huge":      `{"status":"ok","nodes":[{"label":"` + strings.Repeat("a", maxReplyBytes) + `"}]}`,
	} {
		if _, err := ValidateHosted([]byte(bad), 1, "p"); !errors.Is(err, ErrInvalidTree) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// A view service that shows nothing now has a tree without nodes, and may still say that it had no time to look.
func TestAHostedProcessThatShowsNothing(t *testing.T) {
	for reply, cut := range map[string]bool{`{"status":"ok","nodes":[]}`: false, `{"status":"ok"}`: false, `{"status":"ok","nodes":[],"ax_budget_hit":true}`: true} {
		if tree, err := ValidateHosted([]byte(reply), 1, "p"); err != nil || len(tree.Nodes) != 0 || (tree.Cut != nil) != cut {
			t.Errorf("%s: %+v %v", reply, tree, err)
		}
	}
}

func TestValidateSheetIsASheetOnlyWhileUp(t *testing.T) {
	face := ValidateSheet([]byte(`{"configuration":"x","pid":7,"service":"com.apple.LocalAuthenticationUIService","up":true}`))
	if face == nil || *face != (observe.SystemSheet{Name: "Face ID", Service: "com.apple.LocalAuthenticationUIService", PID: 7}) {
		t.Fatalf("Face ID's: %+v", face)
	}
	if pad := ValidateSheet([]byte(`{"pid":7,"service":"com.apple.LocalAuthenticationUIService","touch":true,"up":true}`)); pad == nil || pad.Name != "Touch ID" {
		t.Fatalf("an iPad's: %+v", pad)
	}
	if other := ValidateSheet([]byte(`{"pid":7,"service":"com.example.Sheet","up":true}`)); other == nil || other.Name != "com.example.Sheet" || other.Service != other.Name {
		t.Fatalf("another program's: %+v", other)
	}
	for _, none := range []string{`{"up":false}`, `{"up":true}`, `{"service":"x","up":false}`, `{"service":"x","up":1}`, `{"service":"x"`, ``, `[]`,
		`{"service":"two words","up":true}`, `{"service":"com.example.Sheet\u001b[31m","up":true}`, `{"service":"com.example.Sheet\n","up":true}`,
		`{"service":"` + strings.Repeat("x", 129) + `","up":true}`} {
		if got := ValidateSheet([]byte(none)); got != nil {
			t.Errorf("%s: %+v", none, got)
		}
	}
}

func TestValidateAlertIsAnAlertOnlyWhileVisible(t *testing.T) {
	alert, err := ValidateAlert([]byte(`{"state":"visible","title":"T\u001b[31m","message":"M","serial":4,"buttons":[{"title":"OK","frame":[1,2,3,4]}]}`))
	if err != nil || alert == nil || alert.Title != "T�[31m" && strings.ContainsRune(alert.Title, 0x1b) || alert.Serial != 4 || len(alert.Buttons) != 1 {
		t.Fatalf("%+v %v", alert, err)
	}
	if got, err := ValidateAlert([]byte(`{"state":"answered","title":"T"}`)); got != nil || err != nil {
		t.Fatalf("an answered alert is none: %+v %v", got, err)
	}
	if _, err := ValidateAlert([]byte(`{"state":"visible","serial":9007199254740993}`)); err == nil {
		t.Fatal("a serial beyond 2^53 must be refused")
	}
	if _, err := ValidateAlert([]byte(`{"state":"visible","buttons":[{"title":"x","frame":[1e30,0,0,0]}]}`)); err == nil {
		t.Fatal("a frame out of range must be refused")
	}
}

func TestValidateHitAndHosts(t *testing.T) {
	if hit, err := ValidateHit([]byte(`{"status":"ok","answers":[0,1],"remote_views":2}`)); err != nil || len(hit.Answers) != 2 || hit.RemoteViews != 2 {
		t.Fatalf("%+v %v", hit, err)
	}
	if _, err := ValidateHit([]byte(`{"status":"error"}`)); err == nil {
		t.Fatal("a refused hit test must not be read")
	}
	hosts, err := ValidateRemoteHosts([]byte(`{"status":"ok","hosts":[{"ctx":1,"f":[0,0,1,1]},{"ctx":2,"f":[1e30,0,1,1]}]}`))
	if err != nil || len(hosts) != 1 || hosts[0].Ctx != 1 {
		t.Fatalf("%+v %v", hosts, err)
	}
}
