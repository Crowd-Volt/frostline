//go:build !unix

package rn

import (
	"errors"
	"os"
)

func lockFile(*os.File) error { return errors.New("rn push needs a Unix host") }
