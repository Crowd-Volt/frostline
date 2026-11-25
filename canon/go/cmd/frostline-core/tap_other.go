//go:build !linux

package main

import (
	"context"

	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

func configureNativeTap(context.Context, *service.Config, *schema.Catalog, string, uint32, model.Owner) (func() error, error) {
	return func() error { return nil }, nil
}
