package callerio

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"math"
	"strconv"
	"strings"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/internal/strictjson"
	"frostline/schema"
)

const maxLaunchSecretsSource = 1 << 20

var (
	errLaunchSecretInput = errors.New("cannot read --secrets as a private JSON object")
	errLaunchSecretRefs  = errors.New("--secrets requires --secret-env or --secret-arg and values for every reference")
	// errLaunchArgs is a typed up call that does not decode: no secret option is to blame (REVIEW-1561-r1 nit 5).
	errLaunchArgs = errors.New("invalid up arguments")
)

// LaunchSecrets resolves referenced values from caller-owned input and removes the source path from args.
func LaunchSecrets(ctx context.Context, args schema.RawArgs, home string, stdin io.Reader) (map[string]string, error) {
	raw, err := json.Marshal(args)
	if err != nil {
		return nil, errLaunchArgs
	}
	decoded, err := schema.DecodeArgs("up", raw)
	up, ok := decoded.(*schema.UpArgs)
	if err != nil || !ok || up == nil {
		return nil, errLaunchArgs
	}
	refs, err := schema.LaunchSecretNames(up)
	if err != nil {
		return nil, err
	}
	if up.Secrets == nil && len(refs) == 0 {
		return map[string]string{}, nil
	}
	if up.Secrets == nil || *up.Secrets == "" || len(refs) == 0 {
		return nil, errLaunchSecretRefs
	}
	source := stdin
	if *up.Secrets != "-" {
		file, openErr := privateSecretFile(ctx, *up.Secrets, home, errLaunchSecretInput)
		if openErr != nil {
			return nil, errLaunchSecretInput
		}
		defer func() { _ = file.Close() }()
		source = file
	}
	if source == nil {
		return nil, errLaunchSecretInput
	}
	data, err := io.ReadAll(io.LimitReader(contextReader{ctx: ctx, reader: source}, maxLaunchSecretsSource+1))
	if err != nil || len(data) > maxLaunchSecretsSource || !utf8.Valid(data) || strictjson.Validate(data) != nil {
		return nil, errLaunchSecretInput
	}
	var table map[string]json.RawMessage
	if err := json.Unmarshal(data, &table); err != nil || table == nil {
		return nil, errLaunchSecretInput
	}
	values := make(map[string]string, len(refs))
	for name := range refs {
		raw := table[name]
		if len(raw) == 0 || bytes.Equal(raw, []byte("null")) {
			if head, tail, ok := strings.Cut(name, "."); ok {
				var nested map[string]json.RawMessage
				if json.Unmarshal(table[head], &nested) == nil {
					raw = nested[tail]
				}
			}
		}
		value, ok := launchSecretString(raw)
		if !ok {
			return nil, errLaunchSecretRefs
		}
		values[name] = value
	}
	if err := wire.ValidateLaunchSecrets(values); err != nil {
		return nil, err
	}
	if err := schema.CheckLaunchSecretEnv(up, values); err != nil {
		return nil, err
	}
	delete(args, "secrets")
	return values, nil
}

func launchSecretString(raw json.RawMessage) (string, bool) {
	if len(raw) == 0 {
		return "", false
	}
	switch raw[0] {
	case '"':
		var value string
		err := json.Unmarshal(raw, &value)
		return value, err == nil
	case '-', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9':
		text := string(raw)
		if !strings.ContainsAny(text, "eE.") {
			if text == "-0" {
				return "0", true
			}
			return text, true
		}
		number, err := strconv.ParseFloat(text, 64)
		if err != nil {
			return "", false
		}
		abs := math.Abs(number)
		if abs >= 1e16 || (abs != 0 && abs < 1e-4) {
			return strconv.FormatFloat(number, 'e', -1, 64), true
		}
		text = strconv.FormatFloat(number, 'f', -1, 64)
		if !strings.ContainsRune(text, '.') {
			text += ".0"
		}
		return text, true
	default:
		return "", false
	}
}
