// A bug report of the device's last session as an artifact, and removing a build by name, from a script (codemode-parity B1).
// The removal names a build that is not there, so the example changes nothing: it shows the error a script catches.
const report = d.report({shots: 1, maxMb: 10});
const head = report.artifact ? d.artifacts.read(report.artifact.id, {range: {length: 64}}) : null;
let missing = null;
try {
    d.app.remove("no-such-build");
} catch (error) {
    missing = error.code;   // not-found: the message lists the builds there are
}
return {
    session: report.session,
    screenshots: report.screenshots,
    artifact_kind: report.artifact ? report.artifact.kind : null,
    read_bytes: head ? head.bytes : 0,
    remove_missing: missing,
};
