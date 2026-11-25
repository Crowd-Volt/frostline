#!/bin/bash
# The sudo-rules step of the sealed B10 installer (canon4.37.18, kit b1651739e417), unchanged. It predates versioned rules.
SUDOERS_APPLY_PY='
import os, sys
tmp, dst = sys.argv[1:3]
fd = os.open(tmp, os.O_RDONLY)
try:
    os.fsync(fd)
finally:
    os.close(fd)
os.replace(tmp, dst)
dfd = os.open(os.path.dirname(dst), os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(dfd)
finally:
    os.close(dfd)
'
{
  printf '%s\n' "# Frostline (install.sh). The service user's PID-scoped teardown and diagnostics helpers:"
  # review 19/20 (root's ninth and tenth reads): the service account's helper line names the verbs it actually uses. The
  # wildcard `frostline_mount.py *` also covered `forward-guard --uninstall-units`, so the teardown was reachable through
  # the service account's sudo even though the helper refused it; the teardown now lives in an installer-only script
  # (frostline_guard_uninstall.py) and this line cannot name it. `forward-guard --check` is the doctor's inspection.
  # `tmpfs` is the launcher's private prefix mount (runner/run.sh); dropping it silently sends an eligible launch to disk.
  svc_rule="/usr/bin/python3 -B $PREFIX/stack/tools/killrun.py *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py mount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py umount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py tmpfs *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-install *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-mount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-umount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-remove *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py forward-guard --check, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py net-lock *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_nsguard.py *, /usr/bin/python3 -B $PREFIX/stack/tools/stallsnap.py *, /usr/bin/bash $PREFIX/stack/tools/sigtrace.sh *"
  printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: $svc_rule"
  printf '%s\n' "# The frostline command keeps these when it hands a command to the service user:"
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_OUTPUT FROSTLINE_CALLER NO_COLOR COLUMNS\""
  # canon4.33: and the UI-test overrides and app-child variables (sudoers env_keep '*' wildcards; MEASURED build stream: without
  # them `frostline test` from the admin's client lost FROSTLINE_UITEST_* and FROSTLINE_CHILD_ENV_* on the way to the service user)
  # w3-fixes r6: and FROSTLINE_UITARGET_*, the off switches of the modules a UI test's app under test gets (UITARGET_SHARE_SHEET,
  # UITARGET_STATUS_BAR, ...): MEASURED lab-m1 `FROSTLINE_UITARGET_SHARE_SHEET=0 sudo -n -u frostline env` printed nothing, so the
  # switch set for `frostline test` never reached run.py (FROSTLINE_UITEST_* and FROSTLINE_CHILD_ENV_* crossed)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_UITEST_* FROSTLINE_UITARGET_* FROSTLINE_CHILD_ENV_*\""
  # canon4.35.1 (build stream, team box: several frostline-users): the variables the docs tell callers to set; without them
  # FROSTLINE_DEVICE silently did nothing for anyone but the service user (--device worked)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_DEVICE FROSTLINE_DEVICE_SLOTS FROSTLINE_EXEC_SLOTS\""
  # active density r2 review (#1179): the bootstrap evidence layout's off switch (=0 keeps the flat names). Without this the plain spelling
  # was dropped by sudo's env_reset from any account but the service user's; run.py reads only the value `0`, never a path.
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_BOOTSTRAP_EVIDENCE_DIR\""
  # canon4.37.2: the CPU split switch the known-issues page names (4.37.1: ignored from a user account, the name was dropped here)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_RESERVE_ON_8\""
  # active density r2 review (#1177): the raster pool's wait-mode switch (spin = the 4.37.11 pool). Without this the plain spelling was
  # dropped by sudo's env_reset from any account but the service user's; only the value `spin` means anything to run.py.
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_SW_RASTER_WAIT\""
  # lab 3 v166 (root ruling): the per-call settings the user docs name. sudo's env_reset dropped them, so from any account but the
  # service user's they silently did nothing (MEASURED lab 3 v165: FROSTLINE_APP_DATA_PERIOD never reached the supervisor).
  # Only switches and numbers that change the caller's own launch: no path the service user would run, read or write, and no
  # machine policy. tools/tests/test_sudo_env_keep.py holds each user-documented name that stays out, with its reason.
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_APP_DATA_PERIOD FROSTLINE_DYLD_CACHE FROSTLINE_XCT_DYLD_CACHE FROSTLINE_XCT_DERIVED\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_EXEC_TIMEOUT FROSTLINE_FRAMELOGS FROSTLINE_NO_PROGRESS FROSTLINE_READY_ALERT_S FROSTLINE_TREE_WAIT FROSTLINE_FLOW_AX_TREE\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_GLASS_NATIVE FROSTLINE_GLASS_GAUSS_ORIGINAL FROSTLINE_HOST_HOME FROSTLINE_INTERFACE_COORDS\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_IOHID_INJECTOR FROSTLINE_OCR_FETCH FROSTLINE_PREWARM_KBD FROSTLINE_PLAN_NATIVE FROSTLINE_TAP_SHADOW\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_MONITOR_MIN_PERIOD_S\""   # active density r2: its off switch, from any account
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_ADAPTIVE_RATE\""   # active density r3: the adaptive frame rate's switch (FROSTLINE_ADAPTIVE_RATE=1), from any account
  # go-device-worker: the rollback switch for the resident Go worker (FROSTLINE_GO_WORKER=0 keeps the Python residents)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_GO_WORKER\""
  # Forward setup enters the privileged supervisor directly so sudo still knows the member's uid.
  forward_rule="/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py forward-run *"
  # review 13 I1: on a team box a forward must come from the member's own account (request() refuses the service uid
  # there, and device code runs as the service user), so the service user gets no root forward-run at all; the
  # %frostline-users line below is the way in. Single-user boxes keep it: the box has no member to name the caller.
  if [ "$TEAM" != 1 ]; then
    printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: $forward_rule"
  fi
  if [ "$ADMIN_RULE" = 1 ] && [ -n "$ADMIN" ]; then
    printf '%s\n' "# The admin who installed Frostline runs it without a password (only this command, only as $SVC_USER):"
    printf '%s\n' "$ADMIN ALL=($SVC_USER) NOPASSWD: $PREFIX/bin/frostline"
    printf '%s\n' "$ADMIN ALL=(root) NOPASSWD: $forward_rule"
  fi
  if [ "$TEAM" = 1 ]; then   # lab 4 L4-0226: everyone in frostline-users runs it (as themselves to the CLI: sudo names them)
    printf '%s\n' "# Team box: members of frostline-users run frostline (only this command, only as $SVC_USER):"
    printf '%s\n' "%frostline-users ALL=($SVC_USER) NOPASSWD: $PREFIX/bin/frostline"
    printf '%s\n' "%frostline-users ALL=(root) NOPASSWD: $forward_rule"
  fi
} > "$SUDOERS_TMP"
