package hostfacts

import (
	"frostline/adapters/autopsy"
	"frostline/ports"
)

// NewAutopsy is the engine behind `frostline autopsy`: the analysis of a retained run's folder, with the forwards that went down
// named from the device's forward folder.
func NewAutopsy() ports.AutopsyEngine { return &autopsy.Engine{Forwards: ForwardsDown} }
