// Say which step crashed the app, and keep the call that saw it: the handler runs after that call returns.
const crashes = [];
d.when("crash", e => crashes.push({after: e.call, code: e.code ?? null}));
for (const step of ["Open", "Save", "Close"]) {
    d.tap(step);
    if (crashes.length) break;
}
console.log(JSON.stringify(crashes));
