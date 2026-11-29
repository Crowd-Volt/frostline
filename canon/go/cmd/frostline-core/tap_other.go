//go:build !linux

package main

import (
	"context"

	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

func configureNativeTap(context.Context, *service.Config, *schema.Catalog, *sqlite.Store, string, string, uint32, model.Owner, *legacyBridge) (func() error, error) {
	return func() error { return nil }, nil
}
