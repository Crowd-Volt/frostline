/* Which app this process is: for the pieces that are only for apps not Apple's (motion_sim.m, linux-camera/camera_sim.m, and
 * app-runner/text_input.m before it loads the camera).
 *
 * The app that `frostline up` starts has its bundle id in LINUX_UI_OBSERVER_BUNDLE. A job of the display host (the app under a UI test,
 * a view service, an extension) inherits that variable from the app the phone was started with, which under a UI test is the test's
 * runner. So a job's own name counts first: launchd's XPC_SERVICE_NAME, which is UIKitApplication:<bundle id> for an app. */
#ifndef FL_APP_NAME_H
#define FL_APP_NAME_H
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* the bundle id of the app this process is, or "" when it is none (built into FrostlineHostedTree.dylib: an extension too) */
static inline const char *fl_app_name(void)
{
	static const char app[] = "UIKitApplication:";
	const char *name = getenv("XPC_SERVICE_NAME");
	if (name && !strncmp(name, app, sizeof app - 1))
		return name + sizeof app - 1;
#if FROSTLINE_HOSTED_TREE
	return "";
#else
	name = getenv("LINUX_UI_OBSERVER_BUNDLE");
	return name ? name : "";
#endif
}

/* an app, and not one of Apple's */
static inline bool fl_app_is_theirs(void)
{
	const char *name = fl_app_name();
	return *name && strncmp(name, "com.apple.", 10) != 0;
}
#endif
