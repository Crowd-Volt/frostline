// The app is already up (`frostline up`). An expectation that is not met fails the run with what was on screen.
d.tap("Increment", { expect: { visible: "Count: 1" } });
return d.look().labels.map((l) => l.label);
