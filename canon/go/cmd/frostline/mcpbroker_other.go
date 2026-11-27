//go:build !linux

package main

import "context"

const mcpBrokerCommand = "_mcp-broker"

func (app *frontend) mcpBroker(context.Context) int { return 2 }
