package netcalls

import (
	_ "embed"
	"encoding/json"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/domaintest"
)

// secretCall is one call of testdata/secrets.json, in which a made-up secret lies in every place where one can be.
type secretCall struct {
	Asked  map[string]string `json:"asked"`
	Got    map[string]string `json:"got"`
	URL    string            `json:"url"`
	Sent   []byte            `json:"sent"`
	Answer []byte            `json:"answer"`
	Cut    bool              `json:"cut"`
}

//go:embed testdata/secrets.json
var secretsJSON []byte

type secretCalls struct {
	Secrets map[string]string `json:"secrets"` // each secret, and where it lies
	Plain   []string          `json:"plain"`   // words that are no secret
	Calls   []secretCall      `json:"calls"`
}

func secretsFile(t *testing.T) secretCalls {
	t.Helper()
	var all secretCalls
	if err := json.Unmarshal(secretsJSON, &all); err != nil {
		t.Fatal(err)
	}
	return all
}

// shown is everything the veil lets through of the calls.
func shown(all *secretCalls, show ...string) string {
	var out strings.Builder
	for i := range all.Calls {
		call, v := &all.Calls[i], NewVeil(show)
		out.WriteString(v.Text(call.URL) + "\n")
		for _, headers := range []map[string]string{v.Headers(call.Asked), v.Headers(call.Got)} {
			for name, value := range headers {
				out.WriteString(name + ": " + value + "\n")
			}
		}
		for _, side := range []struct {
			headers map[string]string
			body    []byte
			cut     bool
		}{{call.Asked, call.Sent, false}, {call.Got, call.Answer, call.Cut}} {
			body, why := v.Body(side.body, side.headers, side.cut)
			out.WriteString(body + why + "\n")
		}
	}
	return out.String()
}

func TestNoSecretIsShown(t *testing.T) {
	all := secretsFile(t)
	if len(all.Secrets) < 300 {
		t.Fatalf("only %d secrets in the file", len(all.Secrets))
	}
	var raw strings.Builder
	for i := range all.Calls {
		call := &all.Calls[i]
		raw.WriteString(call.URL + string(call.Sent) + string(call.Answer))
		for _, headers := range []map[string]string{call.Asked, call.Got} {
			for name, value := range headers {
				raw.WriteString(name + value)
			}
		}
	}
	seen := shown(&all)
	for secret, where := range all.Secrets {
		if !strings.Contains(raw.String(), secret) {
			t.Errorf("%s (%s) is in no call: this test does not look for it", secret, where)
		}
		if strings.Contains(seen, secret) {
			t.Errorf("shown: %s", where)
		}
	}
	for _, word := range all.Plain {
		if !strings.Contains(seen, word) {
			t.Errorf("%q is no secret and is gone", word)
		}
	}
}

func TestShowNamesOneSecretAndNoOther(t *testing.T) {
	all := secretsFile(t)
	seen := shown(&all, "refresh-token")
	for secret, where := range all.Secrets {
		is := strings.HasSuffix(where, ", refresh_token")
		if got := strings.Contains(seen, secret); got != is && !strings.HasPrefix(where, "JSON answer, JSON in a string") {
			t.Errorf("shown %t: %s", got, where)
		}
	}
	bodies := shown(&all, "body")
	for secret, where := range all.Secrets {
		if strings.HasPrefix(where, "broken JSON") && !strings.Contains(bodies, secret) {
			t.Errorf("--show body does not show %s", where)
		}
	}
}

func TestTheVeilSaysWhatItHid(t *testing.T) {
	v := NewVeil(nil)
	v.Headers(map[string]string{"Authorization": "Bearer abc", "Accept": "*/*"})
	if body, why := v.Body([]byte(`{"b": 1, "a": {"Access-Token": "x"}, "list": [1.50, null]}`), map[string]string{"Content-Type": "application/json"}, false); why != "" ||
		body != `{"b":1,"a":{"Access-Token":"(hidden)"},"list":[1.50,null]}` { // members and numbers stay as they came
		t.Fatalf("%q %q", body, why)
	}
	if want := []string{"access-token", "authorization"}; !slices.Equal(v.Names(), want) {
		t.Fatalf("names %v, want %v", v.Names(), want)
	}
	for body, want := range map[string]string{
		`{"a": 1}  trailing password=hunter2`: "it says it is JSON", // not a value and a rest that nobody looked at
		"{\"a\": \"\x1b[2J\"}":                "not text",
	} {
		if shown, why := NewVeil(nil).Body([]byte(body), map[string]string{"Content-Type": "application/json"}, false); shown != "" || !strings.Contains(why, want) {
			t.Errorf("%q: %q %q", body, shown, why)
		}
	}
	if got := NewVeil(nil).Text("a\x1b[31mb\u202ec"); got != "a\ufffd[31mb\ufffdc" {
		t.Errorf("%q", got)
	}
}

func TestAQueryIsReadAsAServerReadsIt(t *testing.T) {
	for text, want := range map[string]string{"a+b%20c%2Fd": "a b c/d", "pass%77ord": "password", "50%": "50%", "%zz": "%zz", "": ""} {
		if got := unquoted(text); got != want {
			t.Errorf("%q: %q, want %q", text, got, want)
		}
	}
}

// Places that calls carry a secret in and that a list of names misses: keys that are not called a token, an address inside an address,
// a name and its value side by side, and a pair behind another word.
func TestSecretsInOtherPlaces(t *testing.T) {
	const secret = "zq9zq"
	header := func(name, value string) string { return NewVeil(nil).Headers(map[string]string{name: value})[name] }
	body := func(kind, text string) string {
		shown, why := NewVeil(nil).Body([]byte(text), map[string]string{"Content-Type": kind}, false)
		return shown + why
	}
	text := func(said string) string { return NewVeil(nil).Text(said) }
	part := "--b\r\nContent-Disposition: form-data; name=password\r\n\r\n" + secret + "\r\n--b--\r\n"
	for name, got := range map[string][2]string{
		"X-Auth-Key":           {header("X-Auth-Key", secret), "(hidden)"},
		"X-Auth":               {header("X-Auth", secret), "(hidden)"},
		"a subscription's key": {header("Ocp-Apim-Subscription-Key", secret), "(hidden)"},
		"a function's key":     {header("x-functions-key", secret), "(hidden)"},
		"address in a header":  {header("Location", "https://a.test/go?next=https%3A%2F%2Fb.test%2Fcb%3Faccess_token%3D"+secret), "https://a.test/go?next=https://b.test/cb?access_token=(hidden)"},
		"address in address":   {text("https://a.test/go?page=2&next=https%3A%2F%2Fb.test%2F%3Fa%3D1%26token%3D" + secret), "https://a.test/go?page=2&next=https://b.test/?a=1&token=(hidden)"},
		"quoted twice":         {text("https://a.test/go?next=b.test%252F%253Ftoken%253D" + secret), "https://a.test/go?next=b.test/?token=(hidden)"},
		"quoted too often":     {text("https://a.test/go?next=%252525252525253Ftoken%252525252525253D" + secret), "https://a.test/go?next=(hidden)"},
		"token as a user":      {text("https://" + secret + "@a.test/x"), "https://(hidden)@a.test/x"},
		"a pair behind a word": {text("sign-in failed: token=" + secret + " (try again)"), "sign-in failed: token=(hidden) (try again)"},
		"YAML":                 {body("text/yaml", "db:\n  password: "+secret+"\n  port: 5432\n"), "db:\n  password: (hidden)\n  port: 5432\n"},
		"Authorization line":   {body("text/plain", "Authorization: Token "+secret+"\nAccept: a"), "Authorization: (hidden)\nAccept: a"},
		"Cookie line":          {body("text/plain", "Cookie: a=1; b="+secret+"\nAccept: a"), "Cookie: (hidden)\nAccept: a"},
		"name and value":       {body("application/json", `[{"name":"password","value":"`+secret+`"},{"name":"page","value":"2"}]`), `[{"name":"password","value":"(hidden)"},{"name":"page","value":"2"}]`},
		"key and value":        {body("application/json", `{"key":"access_token","value":"`+secret+`"}`), `{"key":"access_token","value":"(hidden)"}`},
		"a key alone":          {body("application/json", `{"key":"`+secret+`"}`), `{"key":"(hidden)"}`},
		"userPwd":              {body("application/json", `{"userPwd":"`+secret+`"}`), `{"userPwd":"(hidden)"}`},
		"property list":        {body("application/x-plist", `<?xml?><plist><dict><key>password</key> <string>`+secret+`</string><key>page</key><string>2</string></dict></plist>`), `<?xml?><plist><dict><key>password</key> <string>(hidden)</string><key>page</key><string>2</string></dict></plist>`},
		"element by its name":  {body("text/xml", `<?xml?><r><param name="password">`+secret+`</param></r>`), `<?xml?><r><param name="password">(hidden)</param></r>`},
		"a part's bare name":   {body("multipart/form-data; boundary=b", part), "--b\r\nContent-Disposition: form-data; name=password\r\n\r\n(hidden)\r\n--b--"},
		"no secret, unchanged": {text("https://a.test/go?next=https%3A%2F%2Fb.test%2Fcb%3Fpage%3D2 user=me: x"), "https://a.test/go?next=https%3A%2F%2Fb.test%2Fcb%3Fpage%3D2 user=me: x"},
	} {
		if got[0] != got[1] {
			t.Errorf("%s: %q, want %q", name, got[0], got[1])
		}
	}
}

// A body of the largest size that is kept is read in a moment, whatever stands in it.
func TestALargeBodyIsReadInAMoment(t *testing.T) {
	size := 1 << 20
	if domaintest.RaceDetector() { // forty times slower: a full body took 20 s in the check, which is the limit below
		size >>= 3
	}
	for _, piece := range []string{"a:", "a=b ", "token:", "?a=%25", "<a b=c>", "\"a\":"} {
		began := time.Now() //nolint:forbidigo // a test of how long a call takes
		NewVeil(nil).Text(strings.Repeat(piece, size/len(piece)))
		if took := time.Since(began); took > 20*time.Second {
			t.Errorf("%q: %s", piece, took)
		}
	}
}
