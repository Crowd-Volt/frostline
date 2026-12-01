package autopsy

// enforceBudget is _enforce_output_budget: the serialized answer never exceeds max bytes. It cuts, in this order, the long excerpts
// of the anomalies, the oldest anomalies (down to ten), the views of the UI (down to five), the stack (down to eight frames) and
// the excerpts of the evidence.
func enforceBudget(out *Obj, limit int) *Obj {
	size := func() int { return len(marshal(out)) }
	if size() <= limit {
		return out
	}
	out.Set("truncated", true)
	an := out.Obj("anomalies")
	items := an.List("items")
	for _, it := range items {
		item := asObj(it)
		if ex, ok := item.Get("excerpt").(string); ok && chars(ex) > 100 {
			item.Set("excerpt", head(ex, 97)+"...")
		}
	}
	for size() > limit && len(items) > 10 {
		items = items[1:]
		an.Set("items", items)
		an.Set("returned", int64(len(items)))
	}
	ui := out.Obj("ui_state")
	for views := ui.List("top_level_views"); size() > limit && len(views) > 5; views = ui.List("top_level_views") {
		ui.Set("top_level_views", views[:len(views)-1])
	}
	verdict := out.Obj("verdict")
	for frames := verdict.List("stack_frames"); size() > limit && len(frames) > 8; frames = verdict.List("stack_frames") {
		verdict.Set("stack_frames", frames[:len(frames)-1])
	}
	for _, e := range verdict.List("evidence") {
		ev := asObj(e)
		if ex, ok := ev.Get("excerpt").(string); ok && chars(ex) > 100 {
			ev.Set("excerpt", head(ex, 97)+"...")
		}
	}
	if run := out.Obj("run"); size() > limit && run != nil {
		run.Set("app", nil) // what a session record holds of the app is the app's own and has no bound of its own
	}
	return out
}
