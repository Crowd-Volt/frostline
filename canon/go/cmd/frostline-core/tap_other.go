//go:build !linux

package main

import (
	"context"

	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

func nativeInput(context.Context, service.LegacyRunner, *schema.Catalog, *sqlite.Store, string, string, uint32, model.Owner, *service.Lent) (service.Family, func() error, error) {
	return service.Family{Name: "input"}, func() error { return nil }, nil
}
