// Try an action, check the result and branch. A target that is not on screen is a FrostlineError the script can catch
// (its code is "not-found"); the run goes on. Only a failure that leaves the device unverified ends the run.
try {
    await d.tap("Open Settings");
    return "tapped";
} catch (error) {
    if (error.code !== "not-found") throw error;
    return "not on this screen";
}
