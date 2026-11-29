//go:build !linux

package main

import (
	"context"

	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

func nativeInput(context.Context, service.LegacyRunner, *schema.Catalog, *sqlite.Store, string, string, uint32, model.Owner, *service.PageSlot) ([]service.Native, func() error, error) {
	return nil, func() error { return nil }, nil
}
