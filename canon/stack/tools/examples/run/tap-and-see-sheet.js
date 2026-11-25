// tap_and_diff waits for the screen to hold still (settle_ms, default 300) before it diffs, so a sheet that slides in
// is in `added`. `settled` says whether the screen held still within 3 s.
const result = fl.tap_and_diff("Go");
return result.diff.added.map(row => row.label).join(",");
