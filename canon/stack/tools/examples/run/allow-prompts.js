// Tap Allow on any permission prompt or dialog that shows up while the script runs, then go on.
d.when("alert", e => {
    if (e.alert.actions.some(action => action.label === "Allow")) e.tap("Allow");
});
d.tap("Share Location");
d.wait("Location shared");   // tried once more if a prompt hid the label and the handler tapped Allow
console.log("shared");
