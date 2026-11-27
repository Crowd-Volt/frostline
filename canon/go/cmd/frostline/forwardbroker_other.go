//go:build !linux

package main

import "context"

const brokerCommand = "_forward-broker"

func (app *frontend) forwardBroker(context.Context) int { return 2 }
