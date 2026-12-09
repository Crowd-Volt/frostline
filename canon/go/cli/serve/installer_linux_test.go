package serve

import (
	"strings"
	"testing"

	"frostline/api/https"
	"frostline/cli/remote"
)

// LoadKit refuses an installer with no single, quoted place for the invite: serve would answer GET /i/CODE with a script that
// knows no box, or write the invite in two places.
func TestLoadKitNeedsOnePlaceForTheInvite(t *testing.T) {
	for name, script := range map[string]string{
		"none":     "#!/bin/sh\ninv=''\n",
		"two":      "#!/bin/sh\ninv='" + InviteMarker + "'\n# " + InviteMarker + "\n",
		"unquoted": "#!/bin/sh\ninv=" + InviteMarker + "\n",
	} {
		kit, _ := kitWith(t, []byte("front"), []byte("front"), []byte(script))
		if _, err := LoadKit(kit); err == nil {
			t.Errorf("%s: a kit whose installer has %s place for the invite loaded", name, name)
		}
	}
	kit, _ := kitWith(t, []byte("front"), []byte("front"), []byte(stubInstaller))
	if _, err := LoadKit(kit); err != nil {
		t.Fatal(err)
	}
}

// Kit.Installer writes only an invite the login parser takes back unchanged: whatever reaches it, no quote, space, shell
// character or other code can end up in the script.
func TestInstallerWritesOnlyAPlainInvite(t *testing.T) {
	kit, _ := kitWith(t, []byte("front"), []byte("front"), []byte(stubInstaller))
	k, err := LoadKit(kit)
	if err != nil {
		t.Fatal(err)
	}
	good := https.InstallInvite{Host: "100.64.1.2", Port: 7401, Pin: https.Pin{1}, Code: "K7Q29XPM",
		InviteAnchors: https.InviteAnchors{Core: strings.Repeat("ab", 32), PinSet: strings.Repeat("cd", 32), Seq: 3}}
	body, err := k.Installer(&good)
	want := remote.Invite{Host: good.Host, Port: good.Port, Pin: good.Pin, Core: good.Core, PinSet: good.PinSet, Seq: good.Seq, Code: good.Code}.String()
	if err != nil || string(body) != "#!/bin/sh\ninv='"+want+"'\n" {
		t.Fatalf("%q %v", body, err)
	}
	for name, change := range map[string]func(*https.InstallInvite){
		"quote":     func(i *https.InstallInvite) { i.Host = "a'b" },
		"space":     func(i *https.InstallInvite) { i.Host = "a b" },
		"command":   func(i *https.InstallInvite) { i.Host = "$(id)" },
		"semicolon": func(i *https.InstallInvite) { i.Host = "a;b" },
		"code":      func(i *https.InstallInvite) { i.Code = "K7Q2'9XP" },
		"lower":     func(i *https.InstallInvite) { i.Code = "k7q29xpm" },
		"core":      func(i *https.InstallInvite) { i.Core = "x" },
		"seq":       func(i *https.InstallInvite) { i.Seq = 0 },
		"port":      func(i *https.InstallInvite) { i.Port = 0 },
	} {
		bad := good
		change(&bad)
		if got, ierr := k.Installer(&bad); ierr == nil {
			t.Errorf("%s: wrote %q", name, got)
		}
	}
}
