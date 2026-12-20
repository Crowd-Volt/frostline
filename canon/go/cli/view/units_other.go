//go:build !linux

package view

import (
	"context"
	"errors"
)

// UserUnits on a machine that is not a Frostline box: the view runs where the devices are.
func UserUnits() Units { return noUnits{} }

type noUnits struct{}

var errNotABox = errors.New("frostline view runs on the Frostline box: run it there, or forward its port with ssh -L")

func (noUnits) MainPID(context.Context) (int, error)  { return 0, errNotABox }
func (noUnits) Start(context.Context, []string) error { return errNotABox }
func (noUnits) Stop(context.Context) error            { return errNotABox }
