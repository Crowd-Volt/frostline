const alert = fl.wait_until(snapshot => snapshot.alerts().find(
    item => item.kind === "system" && item.title.includes("Notifications")), 5);
console.log(alert.action("Don't Allow").label);
