// The ParityLab sample's checks as a script: the same steps an agent runs through MCP `execute`.
// Run: frostline up ParityLab, then frostline run check.ts
d.tap("Tabs", {expect: {visible: "Feed Pane"}});
d.tap("Inbox", {expect: {visible: "Inbox Pane"}});
d.tap("Home", {expect: {visible: "Pilot v1 Probes"}});
d.tap("Alert Hit", {expect: {visible: "Show Hosted Alert"}});
console.log("ParityLab sample: 4 checks passed");
