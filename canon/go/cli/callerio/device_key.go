package callerio

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"strings"

	"frostline/private"
	"frostline/schema"
)

// DeviceKey is the key of the private devices a call may reach: the file `up --private FILE` names, else the one KeyEnv names, "" for
// neither. The key goes into the call's own member (wire.Call.DeviceKey), never into its arguments. An `up --private` whose file is not
// a private one is refused; a KeyEnv that cannot be used is told on stderr and the call goes without a key, so that a command on any
// other device does not fail for it.
func DeviceKey(ctx context.Context, verb string, args schema.RawArgs, home string, getenv func(string) string, stderr io.Writer) (key string, err error) {
	text, marshalErr := json.Marshal(args["private"]) // null: an option nobody gave
	if verb == "up" && string(text) != "null" {
		var file string
		if marshalErr != nil || json.Unmarshal(text, &file) != nil || file == "" {
			return "", errors.New("--private takes the file of a key; make one with " + private.MakeKey)
		}
		opened, openErr := privateSecretFile(ctx, file, home, errKeyOpen)
		if openErr != nil {
			return "", fmt.Errorf("--private: %w", openErr)
		}
		defer func() { _ = opened.Close() }()
		key, err = private.ReadKey(opened)
		if err != nil {
			return "", fmt.Errorf("--private: %w", err)
		}
		return key, nil
	}
	file := getenv(private.KeyEnv)
	if file == "" {
		return "", nil
	}
	opened, err := privateSecretFile(ctx, file, home, errKeyOpen)
	if err == nil {
		defer func() { _ = opened.Close() }()
		key, err = private.ReadKey(opened)
	}
	if err != nil {
		_, _ = fmt.Fprintf(stderr, "frostline: %s: %v; the command goes without a key\n", private.KeyEnv, err)
		return "", nil
	}
	return key, nil
}

// KeyEnviron is the environment word that gives a command of this command's own the same key (KeyEnv), whatever folder that one runs in;
// none for no key.
func KeyEnviron(getenv func(string) string) []string {
	file := getenv(private.KeyEnv)
	if file == "" {
		return nil
	}
	if absolute, err := filepath.Abs(file); err == nil && !strings.HasPrefix(file, "~/") {
		file = absolute
	}
	return []string{private.KeyEnv + "=" + file}
}

var errKeyOpen = errors.New("a private device's key must be a file of yours that nobody else can read (chmod 600 it)")
