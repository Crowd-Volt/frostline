package parity

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"os/exec"
	"strings"
	"testing"

	"frostline/domain/redact"
)

// SEC-2527: Go's PEM walk is Python's, byte for byte. On lines of nothing but private key marker pieces no other shape of either
// side acts, so Scrub answers what pem_keys does: Python's frostline_scrub answers here.
func TestPemKeysAreThePythonOnes(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3 to ask")
	}
	const ask = `
import base64, json, random, sys
sys.path.insert(0, sys.argv[1])
import frostline_scrub as FR
pieces = [p.encode() for p in json.loads(sys.argv[2])]
rng = random.Random(2527)
lines = [b"".join(rng.choice(pieces) for _ in range(rng.randint(1, 12))) for _ in range(5000)]
print(json.dumps([[base64.b64encode(x).decode() for x in (line, FR.scrub_bytes(line, (), False))] for line in lines]))
`
	pieces, err := json.Marshal([]string{
		"-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----",
		"-----BEGINRSA PRIVATE KEY-----", "-----END_X PRIVATE KEY-----", "-----ENDPRIVATE KEY-----", "-----BEGIN ----PRIVATE KEY-----",
		"-----BEGIN A-----", "PRIVATE KEY-----", "-----", "--", "-", "\n", " ", "A", strings.Repeat("X", 40), strings.Repeat("A", 700),
		strings.Repeat("X", 1200), "sec",
	})
	if err != nil {
		t.Fatal(err)
	}
	out, err := exec.CommandContext(t.Context(), "python3", "-B", "-I", "-c", ask, "../../stack/tools", string(pieces)).Output() // #nosec G204 -- test oracle
	if err != nil {
		t.Fatal(err)
	}
	var cases [][2]string
	if err := json.Unmarshal(out, &cases); err != nil || len(cases) != 5000 {
		t.Fatalf("%d cases, %v", len(cases), err)
	}
	for _, c := range cases {
		line, _ := base64.StdEncoding.DecodeString(c[0])
		python, _ := base64.StdEncoding.DecodeString(c[1])
		if got := redact.Scrub(line, nil, false); !bytes.Equal(got, python) {
			t.Fatalf("%q\n go     %q\n python %q", line, got, python)
		}
	}
}
