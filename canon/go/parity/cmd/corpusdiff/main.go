package main

import (
	"encoding/json"
	"fmt"
	"os"

	"frostline/parity"
)

func read(path string, decode func([]byte) error) error {
	// #nosec G304 -- the local caller explicitly selects each corpus file.
	data, err := os.ReadFile(path)
	if err == nil {
		err = decode(data)
	}
	if err != nil {
		return fmt.Errorf("%s: %w", path, err)
	}
	return nil
}

func run(args []string) error {
	if len(args) != 3 {
		return fmt.Errorf("usage: corpusdiff MASK BASELINE REPLAY")
	}
	var masks []parity.Mask
	if err := read(args[0], func(data []byte) error { return json.Unmarshal(data, &masks) }); err != nil {
		return err
	}
	var want parity.Case
	if err := read(args[1], func(data []byte) error { return json.Unmarshal(data, &want) }); err != nil {
		return err
	}
	var got parity.Case
	if err := read(args[2], func(data []byte) error { return json.Unmarshal(data, &got) }); err != nil {
		return err
	}
	diffs, err := parity.Compare(&want.Result, &got.Result, masks)
	if err != nil {
		return err
	}
	if len(diffs) != 0 {
		return fmt.Errorf("%s/%s: %v", want.Verb, want.Name, diffs)
	}
	return nil
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
