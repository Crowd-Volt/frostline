const alert = d.wait(() => fl.snapshot().alerts().find(
    item => item.kind === "system" && item.title.includes("Notifications")), {timeout: 5}).value;
console.log(alert.action("Don't Allow").label);
