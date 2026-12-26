package codemode

import (
	"errors"
	"fmt"
	"io"
)

// AnswerSearch prints the page for args as JSON, or {"error": why} for arguments search refuses, with the capabilities of kit.
func AnswerSearch(out io.Writer, kit, args string, devices func() *[]string) error {
	surface, err := Load(KitCapabilities(kit))
	if err != nil {
		return err
	}
	page, err := surface.SearchFor([]byte(args), devices)
	var refused *SearchError
	reply := ""
	switch {
	case errors.As(err, &refused):
		reply = `{"error":` + Quote(refused.Error(), false) + `}`
	case err != nil:
		return err
	default:
		reply = page.Brief(true).PythonJSON(true, false)
	}
	if _, err = fmt.Fprintln(out, reply); err != nil {
		return fmt.Errorf("print the search reply: %w", err)
	}
	return nil
}
