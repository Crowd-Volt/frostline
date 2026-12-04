package mcp

import (
	"context"
	"slices"
	"strings"
	"testing"

	"frostline/codemode"
)

type listing struct {
	reply string
	calls int
}

func (l *listing) Invoke(_ context.Context, argv []string, _ []byte) ([]byte, int, error) {
	if !slices.Equal(argv, codemode.DeviceListCommand()) {
		return nil, 1, nil
	}
	l.calls++
	return []byte(l.reply), 0, nil
}

// The fl.d.ts resource and search declare DeviceName as the caller's devices; a list that cannot be read leaves it any string.
func TestTypesAndSearchNameTheCallersDevices(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	const live = `type DeviceName = "a-1" | "buyer";`
	read := `{"jsonrpc":"2.0","id":1,"method":"resources/read","params":{"uri":"` + typesURI + `"}}`
	for _, tc := range []struct{ reply, want string }{
		{`{"ok":true,"devices":[{"device":"buyer"},{"device":"hidden","internal":true},{"device":"no such name"}]}`, live},
		{`{"ok":false,"error":"permission"}`, "type DeviceName = string;"},
	} {
		invoker := &listing{reply: tc.reply}
		server := &Server{Surface: surface, Invoker: invoker, Device: func() string { return "a-1" }}
		requests := []string{read}
		if tc.want == live { // unread, search keeps declaring only the types its query names
			requests = append(requests, call(2, codemode.ToolSearch, `{"query":"on"}`))
		}
		for _, request := range requests {
			var out strings.Builder
			if err := server.handleLine(t.Context(), []byte(request), &out); err != nil {
				t.Fatal(err)
			}
			// the reply is JSON, and search's page is JSON text inside it
			if got := strings.NewReplacer(`\\\"`, `"`, `\"`, `"`).Replace(out.String()); !strings.Contains(got, tc.want) {
				t.Errorf("%s: no %s in %.600s", request, tc.want, got)
			}
		}
		if invoker.calls != len(requests) {
			t.Errorf("listed %d times", invoker.calls)
		}
	}
	invoker := &listing{}
	server := &Server{Surface: surface, Invoker: invoker}
	var out strings.Builder
	if err := server.handleLine(t.Context(), []byte(call(3, codemode.ToolSearch, `{"query":"deep link"}`)), &out); err != nil || invoker.calls != 0 {
		t.Errorf("a search that names no device listed them: %d %v", invoker.calls, err)
	}
}

// A delegated session's fl.d.ts resource and search name its pinned devices only, and list none: the list the box would
// give holds every device of the account.
func TestADelegatedSessionIsShownOnlyItsPin(t *testing.T) {
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	const all = `{"ok":true,"devices":[{"device":"buyer"},{"device":"pdev"}]}`
	for _, tc := range []struct {
		authority, want string
		lists           int
	}{
		{`{"uid":1000,"scopes":["drive"],"devices":["pdev"],"name":"x"}`, `type DeviceName = "pdev";`, 0},
		{`{"uid":1000,"scopes":["drive"],"devices":[],"name":"x"}`, "", 0},
		{`not an authority`, "", 0},
		{`{"uid":1000,"scopes":["admin"],"devices":[]}`, `type DeviceName = "a-1" | "buyer" | "pdev";`, 2},
	} {
		invoker := &listing{reply: all}
		server := &Server{Surface: surface, Invoker: invoker, Delegated: tc.authority, Device: func() string { return "a-1" }}
		for i, request := range []string{
			`{"jsonrpc":"2.0","id":1,"method":"resources/read","params":{"uri":"` + typesURI + `"}}`,
			call(2, codemode.ToolSearch, `{"query":"on"}`),
		} {
			want := tc.want
			if want == "" && i == 0 { // with no names to hold to, the resource says any string and search declares none
				want = "type DeviceName = string;"
			}
			var out strings.Builder
			if err := server.handleLine(t.Context(), []byte(request), &out); err != nil {
				t.Fatal(err)
			}
			got := strings.NewReplacer(`\\\"`, `"`, `\"`, `"`).Replace(out.String())
			if !strings.Contains(got, want) || tc.lists == 0 && strings.Contains(got, `"buyer" |`) {
				t.Errorf("%s %s: want %s in %.600s", tc.authority, request, want, got)
			}
		}
		if invoker.calls != tc.lists {
			t.Errorf("%s: listed %d times", tc.authority, invoker.calls)
		}
	}
}
