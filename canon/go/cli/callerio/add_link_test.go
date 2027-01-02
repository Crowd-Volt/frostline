package callerio_test

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/cli/callerio"
	"frostline/schema"
)

func addLink(t *testing.T, link string) (source, sig string, transfer *callerio.Transfer, err error) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{"source": quote(t, link)}
	if transfer, err = callerio.Prepare(t.Context(), cat.Parser("app add"), args, "", false); err != nil {
		return "", "", nil, err
	}
	_, _ = json.Unmarshal(args["source"], &source), json.Unmarshal(args["source_sig"], &sig)
	return source, sig, transfer, nil
}

func TestABuildIsAddedFromItsLink(t *testing.T) {
	zip := "PK\x03\x04" + strings.Repeat("build", 1000)
	serve := func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/artifacts/42": // as build services do: a short link that leads to a signed one
			http.Redirect(w, r, "/store/My%20App.zip?signature=secret", http.StatusFound)
		case "/store/My App.zip":
			w.Header().Set("Last-Modified", "Fri, 01 Jan 2027 10:00:00 GMT")
			_, _ = io.WriteString(w, zip)
		case "/named":
			w.Header().Set("Content-Disposition", `attachment; filename="../../MyApp.ipa"`)
			_, _ = io.WriteString(w, zip)
		case "/plain":
			_, _ = io.WriteString(w, "\x1f\x8b"+zip)
		}
	}
	server := httptest.NewServer(http.HandlerFunc(serve))
	defer server.Close()
	for from, name := range map[string]string{"/artifacts/42?signature=secret": "My App.zip", "/named": "MyApp.ipa", "/plain": "plain.tar.gz"} {
		source, sig, transfer, err := addLink(t, server.URL+from)
		if err != nil || filepath.Base(source) != name || len(transfer.Files) != 1 || sig == "" {
			t.Fatalf("%s: %s, identity %q: %v", from, source, sig, err)
		}
		if got, _ := io.ReadAll(transfer.Files[0]); !strings.HasSuffix(string(got), zip) {
			t.Errorf("%s: %d bytes came", from, len(got))
		}
		transfer.Close()
		if _, err = os.Stat(filepath.Dir(source)); !os.IsNotExist(err) {
			t.Errorf("%s: the download stays behind: %v", from, err)
		}
		// the same build again, later: known by its identity, so nothing is copied
		time.Sleep(10 * time.Millisecond)
		_, again, transfer, err := addLink(t, server.URL+from)
		if err != nil || again != sig {
			t.Errorf("%s: the same build is another: %q, then %q: %v", from, sig, again, err)
			continue
		}
		transfer.Close()
	}
}

func TestALinkThatIsNoBuildIsRefusedAndItsSecretNotRepeated(t *testing.T) {
	serve := func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/page":
			_, _ = io.WriteString(w, "\n<!doctype html><title>Build 42</title>")
		case "/text":
			_, _ = io.WriteString(w, "no")
		case "/login":
			w.WriteHeader(http.StatusForbidden)
		case "/broken":
			w.WriteHeader(http.StatusBadGateway)
		case "/short":
			w.Header().Set("Content-Length", "9000")
			_, _ = io.WriteString(w, "PK\x03\x04"+strings.Repeat("x", 2000))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}
	server := httptest.NewServer(http.HandlerFunc(serve))
	defer server.Close()
	gone := httptest.NewServer(http.NotFoundHandler())
	gone.Close()
	for link, want := range map[string]string{
		server.URL + "/page?token=secret":   "a web page",
		server.URL + "/text?token=secret":   "another kind of file",
		server.URL + "/login?token=secret":  "behind a login",
		server.URL + "/none?token=secret":   "404",
		server.URL + "/broken?token=secret": "502",
		server.URL + "/short?token=secret":  "broke off",
		gone.URL + "/x?token=secret":        "could not be fetched",
		"https:///x?token=secret":           "cannot be read",
	} {
		if _, _, _, err := addLink(t, link); err == nil || !strings.Contains(err.Error(), want) || strings.Contains(err.Error(), "secret") {
			t.Errorf("%s: %v", want, err)
		}
	}
}
