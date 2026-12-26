package hostfacts

import (
	"time"

	"frostline/adapters/ax"
	"frostline/ports"
)

// RealLimitsEnv runs this package's tests with the product's own freeze bound.
const RealLimitsEnv = realLimitsEnv

// RealLimitsRun is the -test.run argument of the real-limits child; TestMain honours RealLimitsEnv only with it.
const RealLimitsRun = realLimitsRun

// FreezeUnit is freezeUnit, for the package's external tests.
func FreezeUnit(unit string, on bool) error { return freezeUnit(unit, on) }

// ForkFreezeWait is the freeze bound this process runs with.
func ForkFreezeWait() time.Duration { return forkFreezeWait }

// AskApp is askApp, for the package's external tests.
var AskApp = askApp //nolint:gochecknoglobals // a function under another name

// TypistOf is the reader of `type` on one mailbox.
func TypistOf(mailbox *ax.Mailbox) ports.Typist { return &typist{mailbox: mailbox} }
