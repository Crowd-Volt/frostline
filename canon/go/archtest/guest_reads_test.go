package archtest

import (
	"go/ast"
	"go/token"
	"path"
	"strconv"
	"strings"
	"testing"
)

// Existing host-only callers are allowed to keep their access. New reads in
// production code go through a reviewed host helper or through guest. Every
// entry names, after "host:", the host-owned thing it reads (ruling 36): a
// guest folder is never one of them (guest_paths_test.go).
func hostReadHelper(file, function string) bool {
	switch file + ":" + function {
	case "service/servicetest/golden.go:Check", // host: a test's own record of what a family's refusals answer (testdata)
		"adapters/extension/extension_linux.go:openExtension",            // host: an extension or its manifest, walked from "/" with O_NOFOLLOW and checked
		"adapters/extension/extension_linux.go:Shipped",                  // host: the names of the kit's own extension manifests (globbed; each opened through openExtension)
		"api/local/listen.go:SystemdListener",                            // host: the socket systemd passed (its path is checked, below)
		"api/local/listen.go:CheckSocketPath",                            // host: the core socket's own folder chain and inode, every level checked
		"api/local/listen.go:trustedDir",                                 // host: the account's or root's folders (the overflow uid as ancestors in the launcher's namespace), every level checked
		"api/local/peer.go:statusIdentity",                               // host: /proc status of a connected peer, by pidfd
		"api/local/peer.go:readCgroup",                                   // host: /proc cgroup of a connected peer
		"api/local/peer.go:taskIDs",                                      // host: /proc task list of a connected peer
		"api/local/peer.go:noNewPrivs",                                   // host: /proc status of a connected peer
		"adapters/hostfacts/trust_roots.go:TrustedRoots",                 // host: the development roots a device trusts, files of the device's own trust/roots folder (a device trust)
		"adapters/hostfacts/trust_roots.go:trustedRoot",                  // host: one of them, a regular file checked not to be a link
		"adapters/autopsy/folder_linux.go:rootFD",                        // host: a retained run's folder, pinned and checked to be the one listed
		"adapters/autopsy/folder_linux.go:leadsTo",                       // host: /proc says which file a descriptor of the run folder is
		"adapters/autopsy/folder_linux.go:mountID",                       // host: /proc says which mount a descriptor of the run folder is on
		"adapters/autopsy/folder_linux.go:walk",                          // host: a path of a retained run, opened name by name without links
		"adapters/hostfacts/report_linux.go:Stage",                       // host: a private temp file of the service, unlinked at once, handed back read-only
		"adapters/hostfacts/control_linux.go:openControlDirectory",       // host: pins host state folders component by component, no links
		"adapters/hostfacts/control_linux.go:nativeSupervisor",           // host: /proc of the host supervisor
		"adapters/hostfacts/ref_frame_linux.go:refFrameDir",              // host: pins the host-recorded run directory
		"adapters/hostfacts/ref_frame_linux.go:LockRefInput",             // host: opens the host input lock
		"adapters/hostfacts/ref_frame_linux.go:openDeviceState",          // host: pins the host's device state folders
		"adapters/hostfacts/observation_mailbox_linux.go:Hold",           // host: opens the device's text lock (O_NOFOLLOW, owner and type checked)
		"adapters/hostfacts/observation_mailbox_linux.go:writeCounter",   // host: replaces a counter of the pinned device state folder atomically
		"adapters/hostfacts/ref_frame_linux.go:readRefDoc",               // host: reads the host-owned frame
		"adapters/hostfacts/input_held_linux.go:readPlanCounter",         // host: the plan counter in the pinned state folder, O_NOFOLLOW, owner and type checked, 32 bytes
		"adapters/hostfacts/ref_frame_linux.go:writeRefDoc",              // host: replaces the host-owned frame atomically
		"adapters/hostfacts/webgl_apps_linux.go:AskedForWebGL",           // host: files a bundle id under the pinned agent folder
		"adapters/hostfacts/webgl_apps_linux.go:SetWebGL",                // host: writes the row of a bundle id under the pinned agent folder
		"adapters/hostfacts/webgl_apps_linux.go:word",                    // host: reads that row, no link followed, a few bytes
		"adapters/hostfacts/applink_rows_linux.go:Record",                // host: writes the applinks row of a bundle id under the pinned agent folder
		"adapters/hostfacts/applink_rows_linux.go:row",                   // host: reads that row, no link followed, at most 64 entries
		"adapters/hostfacts/netcalls_linux.go:Read",                      // host: reads a device's waiting fakes under the pinned agent folder, no link followed, owner checked, 32 MiB
		"adapters/hostfacts/netcalls_linux.go:Write",                     // host: writes or removes that file, staged beside it (O_EXCL, O_NOFOLLOW) and renamed
		"adapters/hostfacts/observation_shot_linux.go:SaveScreenshot",    // host: opens the configured host state root
		"adapters/hostfacts/observation_shot_linux.go:openShotDirectory", // host: the run's host-owned shots folder
		"adapters/hostfacts/observation_shot_linux.go:SaveEvidence",      // host: opens the configured host state root; writes the failed expectation's files in the pinned run
		"adapters/hostfacts/observation_shot_linux.go:writeShot",         // host: creates a file inside the pinned host run
		"adapters/hostfacts/cpu_burst_linux.go:readSwitchFile",           // host: the admin's root-owned switch file (cpu-burst, share-boost), O_NOFOLLOW|O_NONBLOCK, regular, owner pinned, 16 bytes
		"adapters/hostfacts/share_boost_linux.go:beginUnitBoost",         // host: the device unit's cpu.weight (read, then written through writeCgroupFile)
		"adapters/hostfacts/share_boost_linux.go:eachThread",             // host: the device unit's cgroup.procs and /proc comm and task lists
		"adapters/hostfacts/share_boost_linux.go:writeCgroupFile",        // host: writes an existing control file of the device unit's cgroup, O_NOFOLLOW, no create
		"adapters/hostfacts/share_boost_notes_linux.go:save",             // host: the core's own boost note in its runtime folder (0700, owner checked), O_NOFOLLOW, renamed into place
		"adapters/hostfacts/share_boost_notes_linux.go:readNote",         // host: one such note, O_NOFOLLOW|O_NONBLOCK, regular, owner pinned, 256 KiB
		"adapters/hostfacts/share_boost_notes_linux.go:Sweep",            // host: lists that folder (names only; each note is read through readNote)
		"adapters/hostfacts/run_records_linux.go:AppendRunFile",          // host: appends to a file of the pinned host run, O_NOFOLLOW|O_NONBLOCK, regular, owner pinned
		"adapters/hostfacts/run_records_linux.go:appendOrRotate",         // host: appends to or rotates that file in the same pinned run folder, O_NOFOLLOW, regular, owner pinned
		"adapters/hostfacts/run_records_linux.go:rotateRunFile",          // host: stages name.new (O_EXCL, O_NOFOLLOW) in the same pinned run folder, regular, owner and nlink 1 pinned
		"adapters/hostfacts/devicefile_linux.go:readDeviceFile",          // host: the configured state folder, only the anchor: each folder and file beneath it is read through guest
		"adapters/hostfacts/cpu_burst_linux.go:setUnitAffinity",          // host: the device unit's cgroup.procs and /proc task lists
		"adapters/hostfacts/fork_linux.go:liveHome",                      // host: the device unit's cgroup.procs, /proc/PID/exe and an O_PATH of /proc/PID/root of a unit process; the home is pinned through adapters/guest
		"adapters/hostfacts/fork_linux.go:freezeUnit",                    // host: the device unit's cgroup.events (cgroup.freeze is written)
		"adapters/hostfacts/fork_linux.go:RunEnd",                        // host: lists the state folder for the account's script run records (run-dev-*.json)
		"adapters/hostfacts/fork_linux.go:readOwnFile",                   // host: one such record, O_NOFOLLOW|O_NONBLOCK, regular, owner pinned, 4 KiB
		"adapters/hostfacts/fork_linux.go:lockHeld",                      // host: that run's lock file, O_NOFOLLOW, a non-blocking shared flock only
		"adapters/hostfacts/fork_linux.go:Recover",                       // host: lists the state's own fork-holds folder (names and times only); a noted unit is thawed through freezeUnit
		"adapters/hostfacts/fork_linux.go:holdNotes",                     // host: the state's own fork-holds folder, O_DIRECTORY|O_NOFOLLOW, owner and mode checked
		"adapters/hostfacts/sleep_linux.go:writeMark",                    // host: writes the mark of a sleeping device in its own state folder, O_EXCL|O_NOFOLLOW, renamed into place
		"adapters/hostfacts/sharedwork_linux.go:sharedWork",              // host: the kernel's list of all locks (/proc/locks)
		"adapters/hostfacts/sharedwork_linux.go:workOf",                  // host: /proc/PID/fd and fdinfo of a process in the device's unit that holds a lock; the names of the files alone, none is opened
		"adapters/hostfacts/prepared_linux.go:LiveHome",                  // host: the live home fork_linux.go liveHome pinned, opened again through its own descriptor (O_DIRECTORY) to list it
		"adapters/hostfacts/prepared_linux.go:openBeneath",               // host: a path beneath the account's state folder (a saved app-data home, the prepared mark), openat2 RESOLVE_BENEATH and O_NOFOLLOW, owner checked
		"adapters/hostfacts/prepared_linux.go:walkBelow",                 // host: a folder below a home opened by LiveHome or openBeneath, openat2 RESOLVE_BENEATH and O_NOFOLLOW
		"adapters/hostfacts/fork_linux.go:readHoldNote",                  // host: one note of that folder, openat O_NOFOLLOW|O_NONBLOCK, regular, owner, 1 KiB
		"adapters/hostfacts/pause_linux.go:readFreeze",                   // host: the device unit's cgroup.freeze (a pause refuses a unit a fork holds; a 0 is not paused, with no systemctl)
		"adapters/hostfacts/pause_linux.go:cgroupFrozen",                 // host: the device unit's cgroup.events, when systemd cannot say whether it is frozen
		"adapters/hostfacts/pause_linux.go:killArmed",                    // host: the device unit's cgroup.procs (and its child cgroups') and the kernel's /proc/PID/timers of each listed pid (a pause never stays frozen over an armed render watchdog)
		"adapters/hostfacts/fork_linux.go:writeHoldNote",                 // host: writes one note of the state's own fork-holds folder, O_NOFOLLOW, and syncs the folder
		"adapters/hostfacts/fork_linux.go:markHoldNote",                  // host: rewrites one existing note of that folder in place (openat O_WRONLY|O_TRUNC|O_NOFOLLOW, no create)
		"adapters/hostfacts/device_clock_linux.go:openControlRun",        // host: the runner's control folder under the pinned state root, 0700, owner pinned
		"adapters/hostfacts/device_clock_linux.go:readControlFile",       // host: a record of that folder, O_NOFOLLOW|O_NONBLOCK, regular, owner pinned, bounded
		"adapters/hostfacts/frame_linux.go:Create",                       // host: a new private file of the runner's control folder, O_EXCL|O_NOFOLLOW, under the pinned folder
		"adapters/hostfacts/frame_linux.go:Lock",                         // host: the freeze's command slot in that folder, O_NOFOLLOW, flock
		"adapters/hostfacts/frame_linux.go:PNG",                          // host: a frame of the freeze in that folder, O_NOFOLLOW|O_NONBLOCK, regular, owner pinned, bounded, PNG magic
		"adapters/hostfacts/frame_step_linux.go:FrameStepHeld",           // host: the take's status records in that folder, lstat and the same bounded reads
		"adapters/hostfacts/frame_step_linux.go:runnerAlive",             // host: the runner's time page under the pinned protected folder, O_NOFOLLOW|O_NONBLOCK, flock only
		"adapters/hostfacts/openurl_linux.go:AdminOrigins",               // host: the administrator's root-owned probe-origins file, O_NOFOLLOW|O_NONBLOCK, folder and file root-owned and not group or world writable, regular, 16 KiB
		"adapters/hostfacts/openurl_linux.go:OwnTailnet",                 // host: /proc/net/fib_trie and /proc/net/if_inet6, the box's own addresses
		"adapters/hostfacts/capability_linux.go:xctestFiles",             // host: the state's machine.json, whether setup put the user's XCTest files in it
		"adapters/hostfacts/openurl_linux.go:SafariProvided",             // host: the state's machine.json and the runtime layer it names, whether the layer holds Safari
		"adapters/hostfacts/stop_linux.go:StandbyClaim",                  // host: STATE/standby-claim.lock, O_NOFOLLOW, the lock `up --warm` holds while it claims a standby
		"adapters/hostfacts/filewatch_linux.go:Look",                     // host: the path a caller named, resolved then opened once (openat2, no link, O_PATH), judged by the path of what was opened
		"adapters/saveddata/clone_linux.go:cloneTree",                    // host: a saved home and the clone made of it, every entry reached from its folder's descriptor, O_NOFOLLOW
		"adapters/saveddata/clone_linux.go:file",                         // host: one file of a saved home, opened O_PATH|O_NOFOLLOW and checked regular before it is read
		"adapters/saveddata/fs_linux.go:openDirAt",                       // host: a folder of the saved data, O_NOFOLLOW|O_DIRECTORY, below a folder the core made
		"adapters/saveddata/fs_linux.go:readMeta",                        // host: a store's meta.json, O_NOFOLLOW|O_NONBLOCK, regular, 1 MiB
		"adapters/saveddata/fs_linux.go:lockAt",                          // host: a store's lock file, O_NOFOLLOW|O_NONBLOCK, owner and links checked
		"adapters/saveddata/saveddata_linux.go:removeTree",               // host: a clone or a snapshot being removed, whose folders may have a mode that cannot be entered
		"adapters/saveddata/saveddata_linux.go:Restore",                  // host: the device's launch lock, O_NOFOLLOW
		"adapters/saveddata/saveddata_linux.go:publish",                  // host: a folder of the saved data, to tell an empty target from one with data
		"adapters/saveddata/copies_linux.go:DropStages",                  // host: lists the notes of the clones being made (names only), a folder the core made
		"adapters/saveddata/copies_linux.go:DropLostStages",              // host: lists the saved data's own device folders (names only)
		"adapters/saveddata/copies_linux.go:dropIn",                      // host: lists a device's stores (names only) for half-made clone stages
		"adapters/saveddata/copies_linux.go:writeNote",                   // host: an empty note in a folder the core made, O_NOFOLLOW|O_NONBLOCK, never read
		"adapters/hostfacts/markers_linux.go:ControlledFieldClasses",     // host: the installed kit's extension folder
		"adapters/hostfacts/markers_linux.go:readInstalled",              // host: a kit file, O_NOFOLLOW|O_NONBLOCK, regular, owner and mode checked, bounded
		"adapters/hostfacts/typist_linux.go:MainThreadWait",              // host: /proc schedstat of a pid placed inside the session's launch
		"api/local/peer.go:sameMountTable",                               // host: /proc/PID/mountinfo of a non-dumpable service peer and of the core
		"adapters/sqlite/boot_linux.go:kernelBootID",                     // host: the kernel's boot id
		"adapters/sqlite/readthrough.go:readThrough",                     // host: the core's own store in its private folder, O_NOFOLLOW, regular, bounded, never kept
		"adapters/workspace/namespace_linux.go:readLauncherRecord",       // host: the launcher's own record in the core's namespace
		"adapters/workspace/namespace_linux.go:hold",                     // host: /proc namespaces and root of a device process, by pinned directory
		"adapters/workspace/namespace_linux.go:checkDeviceProcess",       // host: /proc status of a device process, by pinned directory
		"adapters/workspace/namespace_linux.go:excused",                  // host: /proc status and cgroup of a thread the check refused
		"adapters/workspace/units_linux.go:deviceProcesses",              // host: the cgroup tree of the core's own root: which processes are a device's
		"adapters/workspace/units_linux.go:processesOf",                  // host: /proc task list and status of those processes
		"adapters/workspace/units_linux.go:ownCgroup",                    // host: /proc cgroup of the core itself
		"adapters/workspace/units_linux.go:readCgroupIDs",                // host: a cgroup's member list
		"adapters/workspace/units_linux.go:tableKeyOf",                   // host: /proc mount namespace of a device thread
		"adapters/workspace/units_linux.go:read",                         // host: /proc mount table of a device thread, by pinned directory
		"adapters/workspace/workspacetest/proc.go:Cgroups",               // host: a test's own procfs fixture
		"adapters/workspace/units_linux.go:hold",                         // host: /proc mount namespace and root of a device thread, held open for the check
		"adapters/workspace/namespace_linux.go:standInVouched",           // host: the namespace service's vouch file and /proc of a device-unit process
		"adapters/workspace/namespace_linux.go:vouchedStandIn",           // host: the namespace service's vouch file of the account's own stand-in
		"adapters/workspace/written.go:Stamp",                            // host: lists a --same-path copy the core staged, before any device sees it
		"adapters/workspace/written.go:Add",                              // host: a staged copy the device wrote (test --same-path-rw), through os.Root: no link leads out, plain one-name files
		"adapters/workspace/workspace.go:sweepFolders",                   // host: lists the core-owned device root, or a device's io/ the core made, to remove what a stopped core left
		"adapters/workspace/workspace.go:Sweep",                          // host: lists the core-owned private root to remove what a stopped core left
		"adapters/workspace/workspace.go:sweepStaging",                   // host: lists the state folder for the devices' own folders (names only); each io/ is checked the core's own (0700, no link) before sweepFolders lists it
		"adapters/workspace/take_room.go:CountTakes",                     // host: lists the core-owned private folder for its takes
		"adapters/workspace/take_room.go:TakeRuns",                       // host: lists the same folder; each take's identity is read through readNote
		"adapters/workspace/take_room.go:takeUse",                        // host: walks a take of the core-owned private folder for sizes, opens nothing
		"adapters/workspace/take_room.go:unlocked",                       // host: the core's own lock file in a take, O_NOFOLLOW|O_NONBLOCK
		"adapters/workspace/take_room.go:readNote",                       // host: the core's own notes in a take of the core-owned private folder
		"adapters/workspace/take_sizing.go:PublishTake",                  // host: syncs the staged take folder the core owns before it is published
		"adapters/workspace/namespace_linux.go:CheckNamespaces",          // host: /proc of the core itself
		"service/verbs/lifecycle/test.go:globRuns",                       // host: the .xctestrun files of the core's own copy of a caller's products
		"service/verbs/lifecycle/test.go:readSummary",                    // host: the summary the test runner published in the call's private folder
		"service/verbs/lifecycle/test.go:openPlain",                      // host: one file of the call's private folder, O_NOFOLLOW|O_NONBLOCK, regular, one link
		"service/verbs/lifecycle/test.go:sendJunit",                      // host: the JUnit file the test runner published in the call's private folder
		"service/verbs/lifecycle/test.go:sendTree",                       // host: the evidence files in the call's private folder, regular files only
		"service/verbs/input/multitouch.go:readGestureFile",              // host: the caller's own input descriptor, bounded
		"adapters/appstore/bundle.go:bundlePath",                         // host: a staged app's link, lstat and readlink under the private staging folder
		"adapters/appstore/bundle.go:checkBundleLinks",                   // host: the staged app under the private staging folder
		"adapters/appstore/bundle.go:readInfo",                           // host: the staged or registered app's Info.plist, O_NOFOLLOW|O_NONBLOCK, regular, bounded
		"adapters/appstore/target.go:readBuildVersion",                   // host: the staged app's executable, O_NOFOLLOW|O_NONBLOCK, regular, its load commands bounded
		"adapters/appstore/target.go:readMachine",                        // host: the state's machine.json, the runtime versions it was derived for
		"adapters/appstore/device.go:deviceFiles",                        // host: walks the staged app under the private staging folder, no link followed
		"adapters/appstore/devicemacho.go:openStaged",                    // host: a file of the staged app, O_NOFOLLOW|O_NONBLOCK, regular (callers bound the read)
		"adapters/appstore/extract.go:writeEntry",                        // host: creates a file of the private staging folder, O_EXCL|O_NOFOLLOW
		"adapters/appstore/extract.go:extractZipEntry",                   // host: creates a file of the private staging folder, O_NOFOLLOW
		"adapters/appstore/extract.go:extractTarEntry",                   // host: creates a file of the private staging folder, O_EXCL|O_NOFOLLOW
		"adapters/appstore/extract.go:copyEarlier",                       // host: copies a file this unpack wrote into another of the private staging folder, O_NOFOLLOW
		"adapters/appstore/holdcopy.go:holdOnce",                         // host: a launch's copy of its app, which its device has read-only, O_NOFOLLOW
		"adapters/appstore/holdcopy.go:holdsReceipt",                     // host: the same, its receipt, O_NOFOLLOW|O_NONBLOCK, regular, bounded
		"adapters/appstore/install.go:sweepStaging",                      // host: lists the state's own staging folders
		"adapters/appstore/remove.go:sweepRemoved",                       // host: lists the registry's own folder for what a remove left
		"adapters/appstore/extract.go:findApp",                           // host: the private staging folder
		"adapters/appstore/extract.go:innerApp",                          // host: the private staging folder
		"adapters/appstore/install.go:unpack",                            // host: the private staging folder's input copy, O_EXCL
		"adapters/appstore/install.go:records",                           // host: the registry's records beside the installed app
		"adapters/appstore/install.go:lockAs",                            // host: the registry's install lock, O_NOFOLLOW, owner and mode checked
		"adapters/appstore/install.go:installed",                         // host: the registry's added-by record
		"adapters/appstore/install.go:Kept",                              // host: the registry's source record and installed app
		"adapters/appstore/install.go:MarkAdded",                         // host: the registry's source record
		"adapters/appstore/install.go:AddedVia",                          // host: the registry's source record
		"adapters/appstore/install.go:Sig",                               // host: the staged app's own files
		"adapters/appstore/samebuild.go:sameTree",                        // host: the registered app and the staged one, compared entry by entry
		"adapters/appstore/samebuild.go:Signature",                       // host: the registered app's own files
		"adapters/appstore/samebuild.go:sameBytes",                       // host: one file of each, O_NOFOLLOW|O_NONBLOCK
		"adapters/appstore/dedupe.go:stagedFiles",                        // host: the staged app's files under the private staging folder
		"adapters/appstore/dedupe.go:shareSources",                       // host: lists the account's registry folder and pins each app folder, O_NOFOLLOW|O_DIRECTORY, openat2 beneath it
		"adapters/appstore/dedupe.go:shareOne",                           // host: the staged file (O_NOFOLLOW|O_NONBLOCK) and the registry file at its path, openat2 beneath a pinned app folder, no link, no mount
		"service/verbs/lifecycle/add.go:bakedJS",                         // host: the registered app's top folder (one listing and four stats), to tell a baked-JS build
		"service/verbs/lifecycle/copies.go:buildKindOf",                  // host: a registry app's top folder (one listing and four stats), to tell its kind of build
		"domain/lifecycle/rnbuild.go:BakedJS",                            // host: reads only the app tree it is handed (an fs.FS)
		"adapters/appstore/push.go:fill",                                 // host: the private staging folder's input copy (O_EXCL) and its unpacked list
		"adapters/appstore/push_publish.go:openResolving",                // host: the one open of a push: openat2 beneath a pinned folder, no link, no magic link, and for a tree no mount
		"adapters/appstore/push_publish.go:openHome",                     // host: pins the state folder or the live session's parent before openat2 goes beneath it
		"adapters/appstore/push_publish.go:copyData",                     // host: a file of the private staging folder, O_NOFOLLOW, regular, ours, one link, bounded
		"adapters/appstore/push_publish.go:reap",                         // host: lists the folder a push is about to write, for what a killed push left
		"adapters/appstore/push_publish.go:storeParent",                  // host: pins the state folder, then the saved-data folders under it, O_NOFOLLOW
		"adapters/appstore/push_publish.go:populate",                     // host: lists a folder of the private staging folder
		"adapters/appstore/install.go:treeBytes",                         // host: the installed app's files
		"adapters/appstore/install.go:nativeFiles",                       // host: the installed or staged app's files
		"adapters/appstore/install.go:fingerprint",                       // host: a file of the installed or staged app
		"adapters/appstore/signature.go:signatureOverrun",                // host: a Mach-O file of the staged app, headers only
		"adapters/appstore/signature.go:checkSignatures",                 // host: the staged app
		"internal/keyfile/keyfile.go:create",                             // host: a core key in the core's own control directory, O_EXCL|O_NOFOLLOW, 0600
		"internal/keyfile/keyfile.go:read",                               // host: the same key, O_NOFOLLOW, checked small, regular and private after opening
		"internal/keyfile/keyfile.go:removeStale",                        // host: the names beside that key (the temp files create left), lstat only
		"internal/lastwords/lastwords.go:Keep",                           // host: the core's own control directory, a temp file (O_EXCL, 0600) put in place by a rename
		"internal/metrolog/metrolog.go:readTo",                           // host: the log of the account's own bundler, named by its own session, O_NOFOLLOW|O_NONBLOCK, regular, at most 256 KiB of its end
		"internal/lastwords/lastwords.go:read",                           // host: the same file, O_NOFOLLOW|O_NONBLOCK, regular, bounded
		"internal/apptree/rows.go:Rows",                                  // host: the app tree the caller names, or the copy the registry keeps
		"adapters/hostfacts/saved_data_linux.go:AccountAppDataUsage",     // ruling 36 open: walks app data the guest writes, in the core (to move into the device)
		"adapters/workspace/namespace_linux.go:inspectPinnedThread",      // host: /proc of the core itself
		"adapters/workspace/namespace_linux.go:fullIdentityMaps",         // host: /proc of the core itself
		"adapters/pyruntime/hold_linux.go:runnerAlive",                   // host: the runner's time page, opened below a pinned control folder, never followed
		"adapters/pyruntime/hold_linux.go:readDeviceClockRecord",         // host: the control folder's own record, below a pinned folder
		"adapters/pyruntime/state.go:Doctor",                             // host: this process's own /proc/self/mountinfo (the /proc mount's hidepid)
		"adapters/pyruntime/folder_linux.go:openControlRun",              // host: the control folder, pinned below the state folder, a link never followed
		"adapters/pyruntime/folder_linux.go:pinDir",                      // host: the control folder, pinned below the state folder, a link never followed
		"adapters/pyruntime/folder_linux.go:readControlFile",             // host: the control folder, pinned below the state folder, a link never followed
		"adapters/pyruntime/folder_linux.go:Lock",                        // host: the control folder, pinned below the state folder, a link never followed
		"adapters/pyruntime/folder_linux.go:Create",                      // host: the control folder, pinned below the state folder, a link never followed
		"adapters/pyruntime/folder_linux.go:PNG",                         // host: the control folder, pinned below the state folder, a link never followed
		"adapters/pyruntime/flow.go:extractFlowTree",                     // host: the call's own private run folder, unpacked below an os.Root
		"adapters/pyruntime/flow.go:openFlowPicture",                     // host: the run folder's failure picture, O_NOFOLLOW, regular, owned by the service
		"adapters/pyruntime/runner.go:Detach",                            // host: the background log in the core's own agent folder, O_APPEND|O_NOFOLLOW, written by the job, never read
		"adapters/pyruntime/flow.go:packFlowOutput",                      // host: the run folder's output folder, below an os.Root, plain files only
		"adapters/pyruntime/flow.go:unpackFlowTree",                      // host: the call's own archive in its private run folder, O_EXCL|O_NOFOLLOW
		"adapters/hostfacts/status_kit_linux.go:readBounded",             // host: reads the installed kit's own files
		"adapters/hostfacts/status_kit_linux.go:ReadProfiles",            // host: lists the kit's device profiles
		"adapters/hostfacts/runtimes_linux.go:runtimeDescriptorNames",    // host: the names of the kit's runtime descriptors (ios-*.json; each read through readBounded)
		"adapters/hostfacts/status_linux.go:readStatusRecord",            // host: host session and owner records, owner and mode checked
		"adapters/appstore/legacy.go:legacyFiles",                        // host: an older kit's sidecar files beside the apps, listed to be imported once
		"adapters/appstore/legacy.go:readLegacyRecord",                   // host: one of them, opened without following a link, checked a plain file of this account
		"adapters/hostfacts/saved_data_linux.go:SavedStores",             // host: names the stores of the service's saved app data for a refusal
		"adapters/hostfacts/saved_data_linux.go:savedBytes",              // host: a store's meta.json, O_NOFOLLOW|O_NONBLOCK, bounded
		"adapters/hostfacts/run_records_linux.go:readAppExit",            // host: /proc/PID/stat of the app's process (its pid is a candidate the device wrote, never a path)
		"adapters/hostfacts/run_records_linux.go:belowSession",           // host: /proc stat and cgroup of that process, and the run's launch.stdout through readLaunchRecord
		"adapters/hostfacts/device_numbers_linux.go:pidNames",            // host: /proc/PID/status of a process of the launch unit (its pid is from the unit's cgroup.procs)
		"adapters/hostfacts/runlogs_linux.go:open",                       // host: whether the run's or the controller's unit-cgroup.json is a regular file (O_PATH, no read)
		"api/mcp/journal.go:toolCall",                                    // host: appends to the caller's own journal
		"api/mcp/tools.go:readCheck",                                     // host: the caller's own check file, inside its folders (codemode.Folders)
		"session/keeper.go:keeperLock",                                   // host: the caller's own session lock
		"session/keeper.go:watchable",                                    // host: lists the caller's own session store (names only; Read opens each)
		"session/keeper.go:openMark",                                     // host: a mark in the caller's own session store
		"session/keeper.go:markEnded",                                    // host: a mark in the caller's own session store, written whole and renamed into place
		"session/keeper.go:dropEndedMarks",                               // host: lists the caller's own session store (names only)
		"session/proc_linux.go:processStat",                              // host: a numeric /proc path of the caller's own process
		"session/proc_linux.go:pidNamespace",                             // host: a numeric /proc path of the caller's own process
		"session/proc_linux.go:statFields",                               // host: /proc/PID/stat, by number: who started a command, and when
		"session/proc_linux.go:readProcess",                              // host: a process's /proc/PID/cmdline and fd/0, by number, only compared (is it a shell, does a terminal stand before it)
		"session/store.go:open",                                          // host: opens a record of the account's own session store (readRecord)
		"session/store.go:lockFile",                                      // host: a lock in the account's own session store
		"session/store.go:list",                                          // host: lists the account's own session store and its scopes folder (names only; readIn opens each)
		"session/store.go:AllStarted",                                    // host: lists the account's own session store (names only; readIn opens each)
		"session/store.go:write",                                         // host: the caller's own session store
		"session/store.go:List",                                          // host: the caller's own session store
		"session/store.go:binding",                                       // host: the account's own session id bindings (ids/ID)
		"session/store.go:prune",                                         // host: lists the account's own session store (names only; Read opens each)
		"session/store.go:SettleUnbound",                                 // host: lists the account's own session store (names only; readIn opens each)
		"api/signedmanifest/signed.go:LoadPins",                          // host: the kit's own client-build pin files
		"api/signedmanifest/signed.go:readSmall",                         // host: the signer's own sequence record, O_NOFOLLOW, small, regular
		"adapters/hostfacts/recording_linux.go:Live",                     // host: the core's private take folder, an os.Root of it, O_NOFOLLOW|O_NONBLOCK, regular, owner pinned, bounded
		"adapters/hostfacts/recording_linux.go:Alive",                    // host: the same folder, and /proc/PID/stat of its recorder
		"adapters/hostfacts/recording_linux.go:Complete",                 // host: the same folder
		"adapters/hostfacts/recording_linux.go:Kept",                     // host: the same folder
		"adapters/hostfacts/recording_linux.go:stop",                     // host: the same folder (stop marker, receipt), and /proc of its recorder
		"adapters/hostfacts/recording_linux.go:procStat",                 // host: /proc/PID/stat of the take's recorder
		"adapters/hostfacts/recording_linux.go:processIdentity",          // host: /proc/PID/status, /proc/sys/kernel/random/boot_id: the recorder's identity
		"adapters/hostfacts/forward_down_linux.go:ForwardsDown",          // host: the device's forward folder, written by the host's forward agent
		"adapters/hostfacts/forward_down_linux.go:readForwardRecord",     // host: one record of that folder, a small regular file
		"adapters/hostfacts/forward_down_linux.go:processStart",          // host: /proc/PID/stat of a forward agent
		"adapters/conditions/host_linux.go:put",                          // host: the lock of the device's conditions folder in the state folder
		"adapters/conditions/keeper_linux.go:readDoc",                    // host: the keeper's two records and the account's own presets, in the state folder
		"adapters/conditions/keeper_linux.go:capRead",                    // host: the device unit's cpu.max
		"adapters/conditions/names_linux.go:lockNames",                   // host: the lock of the device's forward folder, shared with the forward agent
		"adapters/hostfacts/forward_files_linux.go:accountNet",           // host: the namespace service's record of this account's forward address range
		"adapters/hostfacts/forward_files_linux.go:List",                 // host: `forward ls` reads and sweeps the device's forward folder
		"adapters/hostfacts/forward_files_linux.go:readForwardFields",    // host: one record of that folder, a small regular file
		"adapters/hostfacts/logs_linux.go:Secrets",                       // host: the kit's own lab fixtures (root-owned), small regular files
		"adapters/hostfacts/ocr_linux.go:ocrHomeEngine",                  // host: the state's own unpacked Tesseract (its lib and tessdata folders)
		"adapters/hostfacts/ocr_fetch_linux.go:lockOCRHome",              // host: the state's OCR fetch lock, O_NOFOLLOW, as Python's frostline_ocr takes it
		"adapters/hostfacts/ocr_fetch_linux.go:ocrDebs",                  // host: the packages this fetch downloaded into its own stage folder
		"adapters/hostfacts/locales_linux.go:load",                       // host: the system's compiled locale archive, read once
		"adapters/hostfacts/locales_linux.go:codeset",                    // host: a compiled system locale's LC_CTYPE (its codeset)
		"parity/cmd/corpusdiff/main.go:read",                             // host: a developer tool reading its own corpus
		"adapters/hostfacts/device_procs_linux.go:ReadDeviceProcs",       // host: the pids of the host cgroups ps queries (device units, served slices): their /proc entries and cwd links
		"adapters/hostfacts/device_procs_linux.go:cgroupPids",            // host: host cgroup.procs of those cgroups
		"adapters/hostfacts/device_procs_linux.go:readCapped",            // host: a host cgroup or /proc file of a pid they list, capped
		"adapters/hostfacts/device_procs_linux.go:bootTime",              // host: the kernel boot time in /proc/stat
		"adapters/autopsy/engine_linux.go:readStageReaps",                // host: the runner's private control folder (0700, this user's, no link), its stage-reaps.json O_NOFOLLOW|O_NONBLOCK, regular, bounded
		"adapters/hostfacts/lifecycle_host_linux.go:HostCPUs",            // host: the host cpuset and online CPU files
		"adapters/hostfacts/lifecycle_host_linux.go:ReadForwards",        // host: the forward records of a device folder the core owns
		"adapters/hostfacts/lifecycle_host_linux.go:pidStart",            // host: /proc/PID/stat of a forward agent
		"adapters/hostfacts/lifecycle_host_linux.go:ReadBgFrozen",        // host: the background build pause record in the agent folder
		"adapters/hostfacts/stophost.go:take",                            // host: a device's pool.lock in the core's own agent folder, O_NOFOLLOW, flock only
		"adapters/hostfacts/stophost.go:bumpEpoch",                       // host: a device's pool-epoch counter in the core's own agent folder
		"adapters/hostfacts/stophost.go:refillRequests",                  // host: the names of the pool's refill requests in the core's own agent folder
		"adapters/hostfacts/stophost.go:generating",                      // host: the names in protected/dyld (a cache generation's staging folder)
		"adapters/hostfacts/stophost.go:readJSON",                        // host: the background build's pause and build records in the agent folder
		"adapters/hostfacts/stoptail_linux.go:traceAbort",                // host: a session's first-touch tracer stop file, lstat; its .abort made O_NOFOLLOW
		"adapters/hostfacts/stoptail_linux.go:readPoolPolicy",            // host: /etc/frostline/pool/warm-pool (nsd binds the folder read-only), lstat-checked with its folder (root's or ours, not writable by others)
		"adapters/hostfacts/stoptail_linux.go:readEpoch",                 // host: a device's pool-epoch counter in the core's own agent folder
		"adapters/hostfacts/stoptail_linux.go:warmKitID",                 // host: the installed kit's manifest, recipe and launch sources, and the state's machine.json, hashed
		"adapters/hostfacts/launchunit_linux.go:pids",                    // host: cgroup.procs under a launch unit's cgroup (the core's own account's user manager names it)
		"adapters/hostfacts/launchunit_linux.go:argv",                    // host: /proc cmdline of a launch unit's process, for the teardown's listing
		"adapters/hostfacts/launchunit_linux.go:kill",                    // host: a launch unit's cgroup.kill, written only (no create)
		"adapters/hostfacts/launchunit_linux.go:waitEmpty",               // host: a launch unit's cgroup.events (populated), polled for POLLPRI
		"adapters/hostfacts/stopfinish_linux.go:bootID",                  // host: /proc/sys/kernel/random/boot_id
		"adapters/hostfacts/stopfinish_linux.go:darlingProcs",            // host: /proc comm of every process (counts mldr, DisplayHost, darlingserver)
		"adapters/hostfacts/stopfinish_linux.go:dropSecrets",             // host: the state's secrets folder (O_PATH), one regular payload unlinked in it
		"adapters/hostfacts/stopfinish_linux.go:dropSecretsFolder",       // host: a start's own folder in it (O_PATH, O_NOFOLLOW, beneath the secrets folder's fd), one payload unlinked in it
		"adapters/hostfacts/stopfinish_linux.go:sweepSecrets",            // host: the state's secrets folder, lstat of each payload (deleted when old)
		"adapters/hostfacts/teardown_inspect_linux.go:openPlain",         // host: every teardown read (mountinfo, run receipt, run logs): O_NOFOLLOW|O_NONBLOCK, regular files only
		"adapters/hostfacts/stopask_linux.go:writeStopFile",              // host: the device's stop marker in the core's own agent folder, O_NOFOLLOW, written only
		"adapters/hostfacts/stopask_linux.go:procComm",                   // host: /proc comm of the process that asked for a stop, or its parent
		"adapters/hostfacts/stopask_linux.go:parentPID",                  // host: /proc stat of a process (its parent)
		"adapters/hostfacts/stopask_linux.go:procParentUID",              // host: /proc status of the process that asked for a stop (its parent and uid)
		"adapters/hostfacts/stopask_linux.go:noteStop",                   // host: the run's stop-requests.jsonl, in the run folder openRunUnder pinned, O_NOFOLLOW, appended only
		"adapters/hostfacts/stopask_linux.go:openRunUnder",               // host: the configured runs folder's parent, to pin the runs folder and the run folder (O_NOFOLLOW, owner checked)
		"adapters/hostfacts/stopask_linux.go:stopExecs",                  // host: the device's exec-slots folder and its records in the core's own agent folder
		"adapters/hostfacts/stopask_linux.go:slotFreed",                  // host: an exec slot's lock, flock only
		"adapters/hostfacts/stopask_linux.go:slotHeld",                   // host: an exec slot's lock, flock only
		"adapters/hostfacts/stopask_linux.go:startTicks",                 // host: /proc stat of an exec slot's holder (its start time)
		"adapters/hostfacts/stopask_linux.go:descendants",                // host: /proc stat of every process (their parents), to end an exec holder's descendants
		"adapters/pyruntime/audio_linux.go:publish",                      // host: the run's audio copy, a new file (O_EXCL, O_NOFOLLOW) in the folder the caller pinned, renamed into place
		"adapters/pyruntime/folder_linux.go:PublishControl",              // host: a launch's control folder (pinned, private to the host user), O_NOFOLLOW, written only
		"adapters/hostfacts/lifecycle_reads_linux.go:ReadApps",           // host: the app registry folder (STATE/apps), bundle names only
		"adapters/hostfacts/lifecycle_reads_linux.go:readRegistryPlist",  // host: a registry app Info.plist: no link, regular, at most 1 MiB, parsed by observe.ParseAppInfo (ruling 38 bounded parse)
		"adapters/hostfacts/lifecycle_reads_linux.go:ReadDeviceTypes",    // host: the kit own device profiles
		"internal/kithome/kithome.go:Dir",                                // host: the installer's recorded prefix, a fixed path
		"internal/kithome/cutinstall.go:readMark",                        // host: the installer's mark beside the kit
		"internal/teambox/teambox.go:Is",                                 // host: root's namespace record of this account, a fixed path
		"adapters/hostfacts/settle_hold_linux.go:SettleHolder",           // host: the lock file a settle watch holds in its device's folder (the Python CLI waits on it)
		"private/book.go:read",                                           // host: one word or mark in the account's own state folder, O_NOFOLLOW, bounded
		"private/book.go:list",                                           // host: lists the account's own private folder (names only; read opens each)
		"private/book.go:syncDir",                                        // host: the account's own private folder, synced only
		"service/reconcile.go:HostBootID",                                // host: the kernel's boot id
		"service/verbs.go:LoadManifest":                                  // host: the kit's verb manifests
		return true
	default:
		return commandReadHelper(file, function)
	}
}

// commandReadHelper has the rows of hostReadHelper that are the command's own side: cli, cmd and codemode.
func commandReadHelper(file, function string) bool {
	switch file + ":" + function {
	case "cli/local/namespace.go:InNamespace", // host: the account's own core unit, to see whether it runs under the launcher
		"cli/local/namespace.go:namespaceUp",                         // host: the namespace service's record of the account's namespace (root-written, read-only)
		"cli/agentdevice/admit_linux.go:socketHolders",               // host: the /proc entries of the account's own processes, to find who holds a loopback socket
		"cli/agentdevice/admit_linux.go:holdsSocket",                 // host: /proc/PID/fd links of one of those processes
		"cli/agentdevice/admit_linux.go:readCmdline",                 // host: /proc/PID/cmdline of a process holding an adapter connection, for the leaked secret
		"cli/view/held_linux.go:listeners",                           // host: /proc/net/tcp and tcp6 of the account's own view unit, the kernel's listening sockets
		"cli/view/held_linux.go:socketsOf",                           // host: /proc/PID/fd links of the view unit's main process, to see that it holds the listener
		"cli/agentdevice/record.go:selfOwner",                        // host: this process's own /proc/self/stat, to name it to the recorder
		"cli/agentdevice/record.go:readFilm",                         // host: the film in the folder that the adapter made for it
		"cli/agentdevice/run.go:privateDir",                          // host: lstat of the caller's own runtime or --config-out folder, owner and mode checked
		"cli/agentdevice/run.go:writeConfig",                         // host: creates the standalone remote config, O_EXCL|O_NOFOLLOW, 0600, in that checked folder
		"cli/team/team.go:processesOf",                               // host: the owners of the /proc folders, to say how many processes a removal ends
		"cli/view/view.go:readPrivate",                               // host: the account's own view token and ready file, O_NOFOLLOW, regular, its own, mode 600
		"cli/callerio/transfer.go:testBase",                          // host: the caller's own products folder, for its .xctestrun files
		"cmd/frostline-core/record_cleanup.go:discard",               // host: the core-owned recordings folder
		"cmd/frostline-core/record_cleanup.go:sweepRecordings",       // host: the core-owned recordings folder
		"cmd/frostline-core/record_directory.go:openRecordDirectory", // host: the core-owned recordings folder
		"cmd/frostline-core/record_directory.go:publishTake",         // host: the core-owned recordings folder
		"cmd/frostline-core/record_directory.go:recordingUsage",      // host: the core-owned recordings folder
		"cmd/frostline-core/record_directory.go:openRecordIdentity",  // host: the core-owned recordings folder
		"cmd/frostline-core/record_directory.go:cleanupArtifacts",    // host: the core-owned recordings folder
		"cmd/frostline-core/record_session.go:recordBootID",          // host: the kernel's boot id
		"cmd/frostline-core/main.go:readFirstLine",                   // host: the core's own configuration files
		"cmd/frostline-core/output.go:sweepPrivateIO",                // host: the core-owned private IO folder
		"cmd/frostline-core/output.go:stageInput",                    // host: the caller's own input descriptor, bounded
		"cli/mcpinstall/confine.go:read",                             // host: the caller's own agent configs, under an os.Root of the config folder, bounded
		"cli/mcpinstall/confine.go:openFolder",                       // host: looks at that folder, then opens the os.Root
		"cli/mcpinstall/confine.go:write",                            // host: stages the new text beside one of them under that os.Root, O_EXCL
		"cli/mcpinstall/refresh.go:skillCopies",                      // host: lists the caller's own ~/.claude-NAME agent config folders (a glob, no read)
		"cli/callerio/add_source.go:SourceSig",                       // host: the caller's own build, stat and bounded reads
		"codemode/folders.go:OpenRoot",                               // host: a folder an agent's tool reads, opened below the folder the person opened to it
		"codemode/folders.go:OpenFile",                               // host: a file an agent's tool reads, opened below the folder the person opened to it
		"codemode/folders.go:missingInside",                          // host: the link names on a path that does not resolve, to say missing only inside a folder
		"cmd/frostline-core/archive_budget.go:installedUsage",        // host: the core-owned installed-apps store
		"cmd/frostline-core/blob_store.go:findPart",                  // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:lockAt",                    // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:admit",                     // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:syncDir",                   // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:open",                      // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:evict",                     // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:usage",                     // host: the core-owned member blob store
		"cmd/frostline-core/blob_store.go:scanMember",                // host: the core-owned member blob store
		"cli/recordanalyze/recordanalyze.go:load",                    // host: the caller's own take (a file, or fixed names in a folder), read as the caller
		"cli/appium/products.go:bundleID",                            // host: the Info.plist of the caller's own --app or --wda bundle
		"cli/appium/products.go:copyBundle",                          // host: the caller's own --app or --wda bundle, copied into this run's stage
		"cli/appium/products.go:writeFile",                           // host: creates a new file (O_EXCL) in this run's own stage
		"cli/appium/listeners.go:Listeners",                          // host: the kernel's /proc/net/tcp and tcp6 tables (who listens on a port)
		"cli/compare/approve.go:LoadApprovals",                       // host: the reviewer's own approvals file
		"cli/compare/bundle.go:ValidateBundle",                       // host: the caller's own .app bundle
		"cli/compare/flow.go:readFlow",                               // host: the caller's own flow file
		"cli/compare/flow.go:copyTree",                               // host: the caller's own flow tree
		"cli/compare/flow.go:publishModes",                           // host: the staged copy of that tree, made by this compare
		"cli/compare/steps.go:ReadPass",                              // host: the observations this compare's own flow calls wrote
		"cli/reviewflow/front_linux.go:Await",                        // host: the review's own job folder (its log)
		"cli/reviewflow/front_linux.go:lastLine",                     // host: the review's own job folder (its log)
		"cli/reviewflow/front_linux.go:hold",                         // host: the review's own job folder (its lock)
		"cli/reviewflow/front_linux.go:stop",                         // host: the same lock, with the number of the process that holds it
		"cli/reviewflow/check_linux.go:sameMovements",                // host: the same folder, the pictures of its movements
		"cli/reviewflow/front_linux.go:Read",                         // host: an answer's folder, which this review wrote
		"cli/reviewflow/front_linux.go:copyAnswer",                   // host: an answer's folder, into the caller's own --out
		"cli/reviewflow/job_linux.go:clearOld",                       // host: the account's own reviews folder
		"cli/reviewflow/job_linux.go:sizeOf",                         // host: the size of the account's own finished reviews
		"cli/reviewflow/slot_linux.go:takeSlot",                      // host: the lock file of a phone for reviews, in the account's own state
		"cli/reviewflow/check_linux.go:playsOf",                      // host: the answer's folder the caller named
		"cli/reviewflow/check_linux.go:fill",                         // host: the same folder, its recordings
		"cli/reviewflow/check_linux.go:sameAnswer",                   // host: the same folder, its pictures
		"cli/reviewflow/check_linux.go:filesSum",                     // host: the build the caller named
		"cli/reviewflow/check_linux.go:fileSum",                      // host: the same build, one file
		"cli/reviewflow/job_linux.go:state",                          // host: the review's own job folder
		"cli/reviewflow/job_linux.go:log",                            // host: the review's own job folder
		"cli/reviewflow/job_linux.go:Play",                           // host: the review's own job folder (its request)
		"cli/reviewflow/script_linux.go:shown",                       // host: a picture of the answer this process wrote
		"cli/reviewflow/steps_linux.go:readBounded",                  // host: the caller's own flow file, regular files only, bounded
		"codemode/artifacts/adopt.go:Take",                           // host: the caller's own store of kept recordings, never followed
		"cli/lookcompare/lookcompare.go:readBounded",                 // host: the caller's own baseline PNG, regular files only, bounded
		"cli/suite/select.go:Select",                                 // host: walks the caller's own suite folder, regular files only, no link followed
		"cli/suite/select.go:timings",                                // host: the previous run's summary.json the caller named
		"cli/suite/select.go:readHead",                               // host: a flow or config of that suite, O_NOFOLLOW, 1 MiB
		"cli/suite/run.go:readReport",                                // host: the report.json a flow call of this suite wrote in the folder it named
		"cli/suite/testplan.go:testTimes",                            // host: the earlier run's summary.json the caller named with --timings
		"cli/simctl/launch.go:io",                                    // host: the picture that this call just wrote in a folder of its own
		"cli/suite/testrun.go:readPart",                              // host: the summary.json a part of this run wrote in the folder it named
		"cli/suite/coverage.go:findLLVM",                             // host: the names of LLVM's tools in the caller's PATH
		"cli/suite/coverage.go:coverage",                             // host: the counts that the parts of this run wrote in the folders it named
		"cli/suite/coverage.go:countingPrograms",                     // host: walks the caller's own test products, regular files only, no link followed
		"cli/callerio/flow_tree.go:copyFlowTree",                     // host: the caller's own flow folder, below an os.Root, no link followed
		"cli/callerio/flow_tree.go:publishFlowModes",                 // host: the staged copy of the flow folder, made by this call
		"cli/callerio/flow_tree.go:localFailurePicture",              // host: the names of the failure pictures in the caller's own state folder
		"cli/callerio/input.go:OpenFile",                             // host: opens the caller's own input file
		"cli/callerio/output.go:openOutputRoot",                      // host: opens the caller's own output directory
		"cli/callerio/output_sync.go:syncOutput",                     // host: the folders above the caller's own output directory, to sync them
		"cli/callerio/transfer.go:installedState",                    // host: reads installed host configuration
		"cmd/frostline/extension_linux.go:openExtension",             // host: opens the caller's extension file without following links
		"cli/newer/newer.go:readHostFile",                            // host: the account's note of the newest release, and the installed kit's record
		"cli/local/namespace.go:ReadKitFile",                         // host: reads fixed metadata names in the installed kit
		"cmd/frostline/routes.go:configuredKit",                      // host: reads installed host configuration
		"cmd/frostline/routes.go:serviceUser",                        // host: reads installed host configuration
		"cmd/frostline/routes.go:installedWrapper",                   // host: reads installed host configuration
		"cmd/frostline/routes.go:kitEnvironment",                     // host: reads installed host configuration
		"codemode/capabilities.go:readBounded",                       // host: the installed kit's own files
		"codemode/brokercmd/account.go:takePlace",                    // host: the lock files of the caller's own runtime folder
		"codemode/brokercmd/account.go:WarmSeat",                     // host: the warm seat locks of the caller's own runtime folder
		"codemode/brokercmd/account.go:noteUnchecked",                // host: looks for its own marker in the caller's runtime or state folder
		"codemode/pinfile/pinfile_linux.go:Open",                     // host: the installed kit's worker or compiler, and its pin
		"codemode/pinfile/pinfile_linux.go:readPin",                  // host: the installed kit's program pin, never through a link
		"codemode/run/worker_linux.go:checkScope",                    // host: the cgroup files of the caller's own worker scope
		"codemode/run/pool_linux.go:boxMemory",                       // host: /proc/meminfo and the memory.max of this process's own cgroups, to size the warm pool
		"codemode/typecheck/compiler_linux.go:allow",                 // host: the compiler's and the check's folders, opened to grant them
		"codemode/capabilities.go:KitRelease",                        // host: the installed kit's own files
		"codemode/artifacts/fs.go:openPath",                          // host: the caller's own artifact root, then each name below it openat O_NOFOLLOW from its parent (frostline_artifacts.open_path)
		"codemode/artifacts/fs.go:openAt",                            // host: one entry of a folder being published, openat O_NOFOLLOW|O_NONBLOCK from that folder's descriptor
		"codemode/artifacts/fs.go:joinRealpath",                      // host: lstat and readlink of the caller's catalog path, to refuse a link on it (Path.resolve)
		"codemode/artifacts/artifacts.go:catalogIDs",                 // host: lists the caller's own catalog folder (names only; each handle is read through openPath)
		"codemode/artifacts/artifacts.go:Publish",                    // host: the catalog's own .lock, O_CREAT|O_NOFOLLOW 0600, flock only
		"codemode/artifacts/artifacts.go:writeData",                  // host: creates data in the private .publish- stage, O_EXCL|O_NOFOLLOW
		"codemode/artifacts/artifacts.go:writeNew",                   // host: creates handle.json in the private .publish- stage, O_EXCL|O_NOFOLLOW
		"codemode/artifacts/artifacts.go:readRange",                  // host: pread of an artifact's data, opened through openPath, regular and the size its handle records
		"codemode/takes/strip.go:recordFrames",                       // host: a region take's own frames.json, in the folder the run made for the take
		"codemode/takes/strip.go:frame",                              // host: a frame PNG of that take folder, decoded within bounds
		"codemode/runpolicy/area.go:areaBytes",                       // host: lists the token's own area under serve's spool to size it (os.walk), following no link
		"codemode/runpolicy/area.go:withLedger",                      // host: serve's own .space-reservations.lock in its configuration folder, O_NOFOLLOW, flock only
		"codemode/runpolicy/area.go:readLedger",                      // host: serve's own space-reservations.json, O_NOFOLLOW|O_NONBLOCK, regular and bounded
		"codemode/runpolicy/area.go:writeLedger",                     // host: creates the ledger's temporary file beside it, O_EXCL|O_NOFOLLOW 0600, then renames it
		"codemode/runpolicy/area.go:processBirth",                    // host: /proc/PID/stat of a reserving process, for its start time
		"codemode/runpolicy/area.go:readApps",                        // host: the token's own app list under serve's configuration folder
		"codemode/runpolicy/area.go:saveApps",                        // host: creates the app list's temporary file beside it, O_EXCL 0600, then renames it
		"codemode/runverbs/paths.go:claimArea",                       // host: the session folder's .area.lock and .session mark in the caller's own area
		"codemode/runverbs/paths.go:joinRealPath",                    // host: readlink of the caller's artifact path, to resolve it as os.path.realpath does
		"codemode/runverbs/paths.go:ReadPlan",                        // host: a staged plan file in the caller's own area, O_NOFOLLOW|O_NONBLOCK, regular and at most 1 MiB
		"codemode/run/admission_linux.go:Policy",                     // host: root's /etc/frostline/run policy file, root-owned and checked before it is read
		"codemode/run/admission_linux.go:Release",                    // host: the run's own holder record in the caller's run state folder
		"codemode/run/admission_linux.go:tryLock",                    // host: a run lock in the caller's run state folder, O_CREAT|O_NOFOLLOW 0600, flock only
		"codemode/run/admission_linux.go:readHolder",                 // host: a run's small holder record in the caller's run state folder
		"codemode/run/admission_linux.go:writeRecord",                // host: creates a holder record's temporary file in the run state folder, O_NOFOLLOW 0600, then renames it
		"codemode/run/broker_generic_linux.go:writtenStamp",          // host: lstat and entry stats of a verb's output in the caller's own area (what the call wrote)
		"codemode/run/broker_picture_linux.go:writePicture",          // host: creates a picture's file in the session's own area, O_EXCL 0600
		"codemode/run/broker_picture_linux.go:dropPictures",          // host: lists the session's own pictures folder (names only), to keep the newest
		"codemode/run/broker_record_linux.go:ownerSpec",              // host: /proc/self/stat of this process, for the recorder's --owner start time
		"codemode/run/results_linux.go:AppendJournal",                // host: the caller's own usage journal, O_APPEND|O_NOFOLLOW 0600
		"cmd/frostline-core/blob_assemble.go:need",                   // host: the core-owned member blob store
		"cmd/frostline-core/blob_assemble.go:pinInputs",              // host: the core-owned member blob store
		"cmd/frostline-core/blob_assemble.go:admitAssembly",          // host: the core-owned member blob store
		"cmd/frostline-core/blob_assemble.go:createLocked",           // host: creates and flocks the assembly file under the cache lock
		"cli/serve/tokens.go:open",                                   // host: the member's own private token directory and database, checked private before every use
		"cli/serve/tokens.go:createPrivate",                          // host: makes the member's database 0600 before SQLite sees it
		"cli/serve/tokens.go:privateSidecars",                        // host: the database's write-ahead files, checked private
		"cli/serve/tokens_legacy.go:importLegacyTokens",              // host: an older kit's tokens.json, imported once under the directory lock
		"cli/serve/tokens_legacy.go:readLegacyTokens",                // host: the same file, opened without following a link, checked private
		"cli/serve/audit.go:open",                                    // host: the member's own append-only audit log, checked private after opening
		"cli/rn/command.go:spawnSession",                             // host: the caller's own RN keeper log, O_NOFOLLOW
		"cli/rn/config.go:readConfigFile",                            // host: the caller's own project defaults file, plain file of theirs, O_NOFOLLOW
		"cli/rn/files.go:readPrivate",                                // host: the caller's own RN state files, O_NOFOLLOW, regular, owned
		"cli/rn/files.go:writePrivateText",                           // host: the caller's own RN state files, O_NOFOLLOW, regular, owned
		"cli/rn/proxy_files.go:openPrivate",                          // host: the caller's own front files, O_NOFOLLOW, regular, owned, one link
		"cli/rn/proxy_peer_linux.go:procRead",                        // host: /proc/net/tcp and /proc/PID/comm of the caller's machine
		"cli/rn/proxy_peer_linux.go:procList",                        // host: /proc and /proc/PID/fd listings of the caller's machine
		"cli/rn/proxy_peer_linux.go:procLink",                        // host: /proc/PID/fd links of the caller's machine
		"cli/rn/push_host.go:hostOpen",                               // host: the caller's own project, release build, export, cache and lock files
		"cli/rn/push_host.go:hostOpenRoot",                           // host: the folder Expo Go is unpacked in, which nothing in it leaves
		"cli/rn/push_host.go:hostReadFile",                           // host: as hostOpen
		"cli/rn/push_host.go:hostReadDir",                            // host: as hostOpen
		"cli/rn/push_host.go:hostReadlink",                           // host: link targets in the caller's own release build and its copy
		"cli/rn/push_host.go:hostGlob",                               // host: as hostOpen
		"cli/rn/push_host.go:hostWalk",                               // host: as hostOpen
		"cli/rn/session.go:lockSession",                              // host: the caller's own RN session lock, O_NOFOLLOW
		"cli/rn/runs.go:runFolders",                                  // host: the caller's own RN state folder, its run-* folders
		"cli/rn/session.go:launch",                                   // host: the caller's own RN forward log, O_NOFOLLOW
		"cli/lforward/files.go:readPrivate",                          // host: the client's own private forward file
		"cli/lforward/files.go:writePrivate",                         // host: the client's own private forward file
		"cli/lforward/files.go:listNames",                            // host: the client's own private forward file
		"cli/lforward/files.go:AcquireLock",                          // host: the client's own private forward file
		"cli/lforward/files.go:LockHeld",                             // host: the client's own private forward file
		"cli/lforward/files.go:awaitLockFree",                        // host: the client's own private forward file
		"cli/lforward/files.go:OpenLog",                              // host: the client's own private forward file
		"cli/lforward/owner_linux.go:readTCPRows",                    // host: the caller's own view of /proc/net/tcp
		"cli/lforward/owner_linux.go:dockerPublishes",                // host: /proc command lines of the caller's machine, for root's docker-proxy
		"cli/serve/lock.go:lockState",                                // host: the member's own private serve lock, and the pid in it
		"cli/serve/forwardbroker.go:peerCgroup",                      // host: /proc cgroup of the connected peer (the member's serve unit)
		"cli/servebox/team.go:adminFile",                             // host: a root-written setting (team.json, serve-listen), checked root-owned after opening
		"cli/serve/journal.go:OpenJournal",                           // host: the member's own upload journal, checked private after opening
		"cli/serve/journal.go:compact",                               // host: the same file, reopened after its rewrite
		"cli/remote/update.go:lockBeside",                            // host: the lock file beside the caller's own executable
		"cli/remote/update.go:hashFile",                              // host: the caller's own executable and its kept previous copy
		"cli/remote/update.go:copyFile",                              // host: the caller's own executable, copied to keep it for rollback
		"cli/serve/clientkit.go:LoadKit",                             // host: the kit's own installer script
		"cli/serve/clientkit.go:Open",                                // host: the kit's own client build, checked against its pin before it is sent
		"cli/remote/caller.go:SelfBuild",                             // host: the caller's own executable, hashed to name this build to the box
		"cli/remote/context.go:OpenStore",                            // host: the caller's own private contexts directory
		"cli/remote/ssh.go:canAsk",                                   // host: the caller's own terminal, to know whether ssh may ask
		"cli/remote/context.go:List",                                 // host: the caller's own private contexts directory
		"cmd/treecensus/main.go:run",                                 // host: an offline tool reading the recorded tree files the operator names, never a live guest path
		"cmd/schemagen/main.go:emit",                                 // host: the generator reads its own source tree
		"cmd/schemagen/main.go:renderCodeMode",                       // host: the generator reads its own source tree
		"cmd/schemagen/main.go:run",                                  // host: the generator reads its own source tree
		"cli/rn/proxy_peer.go:CgroupPath",                            // host: the cgroup v2 tree's folder names and inodes, to find a loopback peer socket's cgroup
		"cli/serve/builds.go:LoadBuilds",                             // host: the kit's own client-build pin files
		"cli/serve/mcpreap.go:readProc",                              // host: procfs of the box's processes, to find an MCP session's own
		"cli/serve/mcpreap.go:find",                                  // host: the same, the list of processes
		"cli/serve/mcpreap.go:realUID",                               // host: the same, a process's account
		"cli/devicehub/shared.go:SharedBox",                          // host: /etc/passwd, a fixed path, to count the accounts people log in to
		"cli/devicehub/token.go:readToken",                           // host: the device hub's own token, in this account's 0700 config folder, lstat-checked (regular, ours, 0600)
		"cli/serve/mcpreap.go:EndAccount":                            // host: /proc/PID/exe of a removed member's processes
		return true
	default:
		return false
	}
}

func rawFileRead(pkg, name string) bool {
	switch pkg {
	case "os", "syscall", "golang.org/x/sys/unix", "io/fs", "io/ioutil":
		switch name {
		case "Open", "OpenFile", "Openat", "Openat2", "OpenRoot", "ReadFile", "ReadDir", "DirFS", "Readlink", "Pread":
			return true
		}
	case "path/filepath":
		return name == "Glob" || name == "Walk" || name == "WalkDir"
	}
	return false
}

func checkGuestReads(t *testing.T, files *token.FileSet, source string, f *ast.File) {
	t.Helper()
	if path.Dir(source) == "adapters/guest" || strings.HasSuffix(source, "_test.go") {
		return
	}
	pkgs := make(map[string]string)
	for _, i := range f.Imports {
		pkg, err := strconv.Unquote(i.Path.Value)
		if err != nil {
			continue
		}
		name := path.Base(pkg)
		if i.Name != nil {
			name = i.Name.Name
		}
		if name == "." && (rawFileRead(pkg, "ReadFile") || rawFileRead(pkg, "Openat") || rawFileRead(pkg, "Glob")) {
			t.Errorf("%s: filesystem dot imports bypass the guest read boundary", files.Position(i.Pos()))
		}
		pkgs[name] = pkg
	}
	for _, decl := range f.Decls {
		if fn, ok := decl.(*ast.FuncDecl); ok && hostReadHelper(source, fn.Name.Name) {
			continue
		}
		ast.Inspect(decl, func(n ast.Node) bool {
			s, ok := n.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			pkg, qualified := s.X.(*ast.Ident)
			if qualified && source == "api/https/identity.go" && pkgs[pkg.Name] == "os" && s.Sel.Name == "OpenRoot" {
				return true // HTTPS identity opens the core-owned key directory.
			}
			if qualified && rawFileRead(pkgs[pkg.Name], s.Sel.Name) {
				t.Errorf("%s: route filesystem reads through adapters/guest or an approved host path helper", files.Position(s.Pos()))
			}
			return true
		})
	}
}

// deviceFileNamer lists the functions that name a run file a device can write (launch.stdout, app.stdout) but read it through
// another function that uses readDeviceFile (#2630). Any other function that names one calls readDeviceFile itself.
func deviceFileNamer(file, function string) bool {
	switch file + ":" + function {
	case "adapters/hostfacts/runlogs_linux.go:allowed", // a path match only; logList.record reads the file through readDeviceFile
		"adapters/hostfacts/runlogs_linux.go:controllerCgroup", // through logList.record
		"adapters/hostfacts/usage_linux.go:stoppedFiles":       // through Usage.regular
		return true
	default:
		return false
	}
}

// checkDeviceFileReads holds main's rule of #2630 for every new reader: production code that names launch.stdout or app.stdout
// reads it with readDeviceFile's guest-file rules, never through openPlain, os or another plain open.
func checkDeviceFileReads(t *testing.T, files *token.FileSet, source string, f *ast.File) {
	t.Helper()
	if strings.HasSuffix(source, "_test.go") {
		return
	}
	for _, decl := range f.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok || fn.Body == nil || deviceFileNamer(source, fn.Name.Name) {
			continue
		}
		var named token.Pos
		reads := false
		ast.Inspect(fn.Body, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.BasicLit:
				if v, err := strconv.Unquote(n.Value); n.Kind == token.STRING && err == nil && (v == "launch.stdout" || v == "app.stdout") &&
					!named.IsValid() {
					named = n.Pos()
				}
			case *ast.CallExpr:
				if id, ok := n.Fun.(*ast.Ident); ok && id.Name == "readDeviceFile" {
					reads = true
				}
			}
			return true
		})
		if named.IsValid() && !reads {
			t.Errorf("%s: %s names a run file a device can write; read it with readDeviceFile (#2630)", files.Position(named), fn.Name.Name)
		}
	}
}

func checkGuestMints(t *testing.T, files *token.FileSet, source string, f *ast.File) {
	t.Helper()
	if path.Dir(source) == "adapters/guest" || path.Dir(source) == "adapters/guest/validated" {
		return
	}
	for _, i := range f.Imports {
		if i.Path.Value != `"frostline/adapters/guest/validated"` {
			continue
		}
		name := "validated"
		if i.Name != nil {
			name = i.Name.Name
		}
		if name == "." {
			t.Errorf("%s: guest evidence types cannot use a dot import", files.Position(i.Pos()))
			return
		}
		ast.Inspect(f, func(n ast.Node) bool {
			s, ok := n.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			pkg, qualified := s.X.(*ast.Ident)
			if qualified && pkg.Name == name && strings.HasPrefix(s.Sel.Name, "Mint") {
				t.Errorf("%s: only adapters/guest may mint validated evidence", files.Position(s.Pos()))
			}
			return true
		})
	}
}
