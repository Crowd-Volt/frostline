package remote

import (
	"strings"
	"testing"
)

var (
	testCore   = strings.Repeat("cd", 32)
	testPinSet = strings.Repeat("12", 32)
)

func TestInviteRoundTrip(t *testing.T) {
	pin := strings.Repeat("ab", 32)
	code := "AAAAAAAAAAAAAAAAAAAAAA"
	for host, url := range map[string]string{"box.example": "https://box.example:7401", "192.0.2.7": "https://192.0.2.7:7401", "fd7a::1": "https://[fd7a::1]:7401"} {
		inv, err := ParseInvite("flinv2:" + host + ":7401:" + pin + ":" + testCore + ":" + testPinSet + ":" + code)
		if err != nil || inv.Host != host || inv.Port != 7401 || inv.Code != code || inv.Core != testCore || inv.PinSet != testPinSet || inv.URL() != url {
			t.Fatalf("%s: %+v %v", host, inv, err)
		}
		if again, err := ParseInvite(inv.String()); err != nil || again != inv {
			t.Fatalf("round trip %s: %+v %v", host, again, err)
		}
		if _, err := ParseInvite(" " + inv.String() + "\n"); err != nil {
			t.Fatalf("surrounding space: %v", err)
		}
	}
}

func TestInviteRefusesDamagedOnes(t *testing.T) {
	pin, code, core := strings.Repeat("ab", 32), "AAAAAAAAAAAAAAAAAAAAAA", testCore
	ps := testPinSet
	for _, bad := range []string{
		"", "flinv2:h:1:" + pin + ":" + code, "flinv2:h:7401:" + pin + ":" + core + ":" + ps, "flinv2:h:7401:" + pin + ":" + core + ":" + ps[:62] + ":" + code,
		"flinv2:h:0:" + pin + ":" + core + ":" + ps + ":" + code, "flinv2:h:70000:" + pin + ":" + core + ":" + ps + ":" + code, "flinv2:h:x:" + pin + ":" + core + ":" + ps + ":" + code,
		"flinv2:h:7401:" + pin[:62] + ":" + core + ":" + ps + ":" + code, "flinv2:h:7401:" + strings.Repeat("zz", 32) + ":" + core + ":" + ps + ":" + code,
		"flinv2:h:7401:" + pin + ":" + core[:62] + ":" + ps + ":" + code, "flinv2:h:7401:" + pin + ":" + strings.ToUpper(core) + ":" + ps + ":" + code,
		"flinv2:h:7401:" + pin + ":" + core + ":" + ps + ":short", "flinv2:h:7401:" + pin + ":" + core + ":" + ps + ":" + code + "!", "flinv2:h/x:7401:" + pin + ":" + core + ":" + ps + ":" + code,
		"flinv2:u@h:7401:" + pin + ":" + core + ":" + ps + ":" + code,
	} {
		if _, err := ParseInvite(bad); err == nil {
			t.Errorf("%q parsed", bad)
		}
	}
}

// An invite from before the core key existed is refused with the way forward, never half-read.
func TestInviteV1IsRefusedWithAHint(t *testing.T) {
	_, err := ParseInvite("flinv1:h:7401:" + strings.Repeat("ab", 32) + ":AAAAAAAAAAAAAAAAAAAAAA")
	if err == nil || !strings.Contains(err.Error(), "ask your admin for a new invite") {
		t.Fatalf("err = %v", err)
	}
}
