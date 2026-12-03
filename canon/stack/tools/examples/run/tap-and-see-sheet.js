// d.tap(.., {settle: true}) returns once the screen has held still, so a sheet that slides in is in the diff of the next look.
const before = fl.snapshot();
d.tap("Go", {settle: true});
const result = fl.snapshot().diff(before);
return result.added.map(row => row.label).join(",");
