package lifecycleverbs

import (
	"encoding/json"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/capability"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// box is this box's facts for the capability check, none when the core reads none.
func (r *Reads) box() capability.Box {
	if r.Box == nil {
		return nil
	}
	return r.Box()
}

// capabilityMarks are the caller's marks for the three answers.
func capabilityMarks(m status.Marks) map[capability.Status]string {
	return map[capability.Status]string{capability.Supported: m.OK, capability.Partial: m.Warn, capability.Unsupported: m.Fail}
}

// requires answers `doctor --requires NAMES`: each named capability for this kit and box with a default launch, in place of the
// machine check. It exits as `unsupported` (12) when one is unsupported; a name the catalog lacks is a usage error that lists
// every name.
func (h *Doctor) requires(c *service.Request, started time.Time, list string) (service.Reply, error) {
	names, err := capability.Parse(list)
	if err != nil {
		return h.refuseUsage(c, "doctor", started, err.Error(), nextstep.Frostline("doctor", "--requires", "push,keychain").Hint("the names stand in one word, with commas")), nil
	}
	rep := capability.Check(names, capability.Launch{}, h.box())
	res := map[string]any{"ok": rep.OK, "mode": "requires", "capabilities": rep.Results, "unsupported": rep.Unsupported}
	if !rep.OK {
		res["error"] = string(service.ClassUnsupported) // as up --requires answers, so CI reads one field for both
	}
	reply, err := h.reply(c, "doctor", started, res, func(m status.Marks) []string { return capability.Lines(&rep, capabilityMarks(m)) })
	if err == nil && !rep.OK {
		reply.Code = service.ExitFor(service.ClassUnsupported)
		reply.Err = service.FailCode(wire.CodeDeviceFailure, "unsupported here: "+strings.Join(rep.Unsupported, ", ")).Wire()
	}
	return reply, err
}

// requiresRefusal is `up --requires NAMES` before anything starts: nil when every named capability is available to this launch
// (its --variant, else the variant its app's saved recipe replays, and this box), else the refusal that names each unsupported
// one with why.
func (r *Reads) requiresRefusal(a *schema.UpArgs, device wire.DeviceID) *service.Failure {
	names, err := capability.Parse(*a.Requires)
	if err != nil {
		return cliFail("usage", err.Error(), nil)
	}
	launch := capability.Launch{Device: string(device), Variant: variantTokens(deref(a.Variant)), Recipe: variantTokens(r.recipeVariant(a))}
	rep := capability.Check(names, launch, r.box())
	if rep.OK {
		return nil
	}
	why := make([]string, 0, len(rep.Unsupported))
	for _, res := range rep.Results {
		if res.Status == capability.Unsupported {
			why = append(why, res.Name+": "+res.Detail)
		}
	}
	return cliFail("unsupported", "This launch lacks what --requires names: "+strings.Join(rep.Unsupported, ", ")+".", map[string]any{
		"why":          strings.Join(why, "; "),
		"next":         nextstep.Frostline("doctor", "--requires", strings.Join(rep.Unsupported, ",")).Hint("it says what each needs"),
		"capabilities": rep.Results,
		"unsupported":  rep.Unsupported,
	})
}

func variantTokens(variant string) []string {
	if variant == "" {
		return nil
	}
	return strings.Split(variant, "+")
}

// recipeVariant is the variant the launch will replay from the app's saved recipe: frostline_human.up_recipe replays it into an
// up of an added app that gives no --variant and no --no-recipe (up_effects.py, after this check). The app is the registry's
// answer for the target, as the launch resolves it; "" when nothing would be replayed or the registry cannot be read.
func (r *Reads) recipeVariant(a *schema.UpArgs) string {
	if a.Variant != nil || isSet(a.NoRecipe) || a.App != nil || a.Target == nil || r.Apps == nil {
		return ""
	}
	apps, err := r.Apps()
	if err != nil {
		return ""
	}
	hit, ok := lifecycle.ResolveApp(apps, *a.Target, "", true)
	if !ok {
		return ""
	}
	for i := range apps {
		if apps[i].Path != hit.Path {
			continue
		}
		var doc struct {
			Recipe struct {
				Variant string `json:"variant"`
			} `json:"recipe"`
		}
		if json.Unmarshal(apps[i].Launch, &doc) == nil {
			return doc.Recipe.Variant
		}
	}
	return ""
}
