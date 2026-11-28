"""CLI declarations and effects for capture."""

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from .host import Host
from .schema import Result
from .specs import MOTION as MOTION
from .specs import RECORD as RECORD
from .specs import MotionArgs as MotionArgs
from .specs import RecordArgs as RecordArgs


def watch_window_seconds(
    seconds: float, max_mb: float, frame_mb: float, interval_ms: float
) -> float:
    """the longest 1x watch window whose frames fit max_mb (a 2% margin under the record fit check)"""
    return min(seconds, 0.98 * max_mb / (frame_mb * 1000.0 / interval_ms))


def check_record_duration(duration: str | float, host: Host) -> None:
    """Refuse take durations that cannot fit even at normal playback speed."""
    import frostline_record as REC

    requested = host.dur(duration, "--seconds", "s", n=1)
    if requested <= 0:
        raise host.Fail("usage", "--seconds must be more than 0")
    if requested > REC.MAX_SECONDS:
        raise host.Fail(
            "usage",
            f"--seconds {duration} exceeds the {REC.MAX_SECONDS:d} host seconds a take may last",
            host_cap_s=REC.MAX_SECONDS,
        )


def _complete_failed_take(
    out: Path,
    host: Host,
    redact: Callable[[dict], dict],
    failure: dict,
    **details: object,
) -> None:
    import frostline_record as REC

    summary = {"frames": 0, "kept": 0, "failure": failure, **details}
    (out / "summary.json").write_text(json.dumps(redact(summary), indent=1))
    REC.complete_identity(out)
    host._record_publish_receipt(out)


def record(
    a: RecordArgs | argparse.Namespace,
    host: Host,
    *,
    session: dict | None = None,
    redact: Callable[[dict], dict] = lambda value: value,
) -> Result:
    """lab 4 L4-0152: every presented frame kept once with its present time (frostline_record.py). --stop DIR ends a
    --background recording and prints its summary."""
    if isinstance(a, RecordArgs):
        a = argparse.Namespace(**asdict(a))
    import frostline_record as REC

    work = getattr(a, "core_record_work", None)
    core_worker = work and os.environ.get("FROSTLINE_RECORD_WORKER")
    if core_worker and (
        not a.core_record_instance
        or a.core_record_instance != os.environ.get("FROSTLINE_RECORD_INSTANCE")
        or not a.core_record_session
        or a.core_record_session != os.environ.get("FROSTLINE_RECORD_SESSION")
    ):
        raise host.Fail("permission", "The deferred recording instance changed.")
    lease = (
        REC.core_worker_lease(work, a.core_record_instance, a.core_record_session)
        if core_worker
        else contextlib.nullcontext()
    )
    try:
        with lease:
            return _record(a, host, session, redact)
    except BlockingIOError as error:
        raise host.Fail(
            "capture-start", "The deferred recording was cancelled."
        ) from error


def _take_authority(
    host: Host, session: dict, core_work: str | None
) -> Callable[..., None]:
    """a take's check that its source is still this session and still the caller's to read. Mid-take, a store that cannot
    be reached is no answer (ruling 1: the take goes on, for the outage bound); its start and end wait for one."""
    down: list[float] = []  # since when no store has answered

    def source() -> None:
        if host.USERS.multi_user():
            host.require_read(session, host.DEVICE)
        if (core_work or host.USERS.multi_user()) and (
            host.read_session_raw() or {}
        ).get("id") != session.get("id"):
            raise host.Fail("permission", "The recording source session changed.")

    def authorize(wait: bool = False) -> None:
        if core_work and (Path(core_work) / "cancelled").exists():
            raise host.Fail("capture-start", "The deferred recording was cancelled.")
        try:
            host.SS.retry(source, host.SS.RESUME_WAIT_S if wait else 0)
            down.clear()
        except OSError as e:
            if not getattr(e, "unreachable", False):
                raise
            down.append(time.monotonic())
            if wait or down[-1] - down[0] >= host.SS.RESUME_WAIT_S:
                raise host.Fail("session", f"The take cannot be authorized: {e}") from e

    return authorize


def _record(
    a: argparse.Namespace,
    host: Host,
    session: dict | None,
    redact: Callable[[dict], dict],
) -> Result:
    import frostline_record as REC

    core_work = getattr(a, "core_record_work", None)
    core_session = getattr(a, "core_record_session", None)
    if core_work and (
        not core_session or (host.read_session_raw() or {}).get("id") != core_session
    ):
        raise host.Fail("permission", "The recording source session changed.")
    if host.USERS.multi_user() and (getattr(a, "status", False) or a.stop):
        host._take_source(a.out)
    try:  # a switch whose recorder was killed keeps the device writing raw frames: whoever looks first removes it
        _s0 = host.read_session()
        if (
            _s0
            and _s0.get("frames")
            and (
                not host.USERS.multi_user()
                or not host.USERS.read_denial(host.AGENT_ROOT, host.DEVICE, _s0)
            )
        ):
            REC.reap_switch(host.frames(_s0), own_pid=os.getpid())
    except Exception:  # noqa: BLE001 - advisory
        pass
    if getattr(
        a, "status", False
    ):  # lab 5 r6: what a running (or finished) take is doing, without stopping it
        try:
            live = json.loads((Path(a.out) / "live.json").read_text())
        except (OSError, ValueError):
            raise host.Fail(
                "not-found",
                f"no recording status at {a.out} (live.json): not a recording directory, or the take has not "
                "started",
                next="frostline record DIR --background ..., then frostline record --status DIR",
            ) from None
        live = dict(live)
        if live.get("state") in (
            "recording",
            "waiting-for-motion",
        ):  # the worker says so while it can; this says it when it cannot
            ident = {}
            try:
                ident = json.loads((Path(a.out) / "session.json").read_text())
            except (OSError, ValueError):
                pass
            gone = (
                host.session_end_info(ident.get("session"))
                if isinstance(ident, dict)
                else None
            )
            alive = host._recorder_alive(a.out)
            if gone:
                live.update(
                    state="session-ended",
                    session_ended=gone,
                    note="the device session is over ({}): the take ends with the "
                    "frames it has; frostline record --stop {} returns them".format(
                        gone["reason"], a.out
                    ),
                )
            elif alive is False:
                live.update(
                    state="recorder-gone",
                    note="the recorder process is no longer running and wrote no summary: frostline "
                    f"record --stop {a.out} returns what is on disk",
                )
        return dict(live, ok=True, out=str(Path(a.out).resolve()))
    if a.stop:
        try:
            summ = REC.stop(a.out, wait=60)
        except (REC.OwnershipError, OSError, ValueError, TypeError) as e:
            if host.OUTS is not None:
                host.OUTS.forget(a.out)
            raise host.Fail(
                "ownership",
                str(e),
                recovery=[
                    {
                        "path": str(a.out),
                        "role": "recording",
                        "state": "retained; stop incomplete",
                        "authorization": "service-administrator",
                    }
                ],
            ) from e
        host._record_publish_receipt(a.out)
        if summ.get(
            "already_ended"
        ):  # lab 5 r11: nothing was stopped; the answer is the ended take's own result
            summ["note"] = (
                "this recording had already ended; this is its result (nothing was stopped)"
            )
        if summ.get(
            "failure"
        ):  # lab 5 r6: the worker's verdict (a still take) is this command's result too
            return dict(
                summ,
                ok=False,
                error=summ["failure"]["kind"],
                message=summ["failure"]["message"],
                next=summ["failure"].get("next")
                or host.NEXT_BY_KIND.get(summ["failure"]["kind"]),
                out=str(Path(a.out).resolve()),
            )
        if summ.get("recovered") and not summ.get(
            "kept"
        ):  # a recorder that died without frames: say so, never a bare failure
            return dict(
                summ,
                ok=False,
                error="recorder-gone",
                message=summ["note"],
                out=str(Path(a.out).resolve()),
            )
        return dict(
            summ,
            ok=not summ.get("error")
            and summ.get("encode_status") != "failed"
            and summ.get("kept", 0) > 0,
            out=str(Path(a.out).resolve()),
        )
    import frostline_region_record as REGION

    element = getattr(a, "element", None)
    rect = getattr(a, "rect", None)
    crop = bool(element is not None or rect is not None)
    if crop:
        try:
            if element is not None:
                REGION.target_args(element)
            if rect is not None:
                rect = REGION.point_rect(rect)
        except REGION.RegionError as error:
            raise host.Fail(error.code, str(error)) from error
        if a.raw or a.region or (element is not None and rect is not None):
            raise host.Fail(
                "usage", "choose one crop target, with PNG frames and without --region"
            )
    region = None
    if a.region:
        try:
            region = [int(float(v)) for v in a.region.split(",")]
            assert len(region) == 4
        except (ValueError, AssertionError):
            raise host.Fail("usage", "--region x,y,w,h (points)") from None
    # Either time unit requested above the wall ceiling is impossible, even
    # before resolving the device. App seconds can only add more wall time.
    default_duration = a.seconds is None
    duration = 10.0 if default_duration else a.seconds
    check_record_duration(duration, host)
    if a.scale not in ("native", "1", "2", "3"):
        raise host.Fail("usage", "--scale native|1|2|3")
    video_format = getattr(a, "video_format", None)
    trim_idle = getattr(a, "trim_idle", None)
    if trim_idle is not None:
        trim_idle = host.dur(
            trim_idle, "--trim-idle", "s", n=host.session_time_scale(session)
        )
        if trim_idle < 0.001:
            raise host.Fail(
                "usage", "--trim-idle caps frame holds at a duration of at least 1 ms"
            )
    if a.raw and (video_format or trim_idle is not None):
        raise host.Fail(
            "usage", "--video-format and --trim-idle encode PNG frames. Drop --raw."
        )
    a.video = a.video or bool(video_format or trim_idle is not None)
    video_format = video_format or "mkv"
    min_frames = getattr(
        a, "min_frames", 1
    )  # the CLI default is 2; a caller that builds its own arguments keeps every take
    start_on_motion, motion_timeout = (
        getattr(a, "start_on_motion", False),
        getattr(a, "motion_timeout", REC.MOTION_TIMEOUT),
    )
    if min_frames < 1:
        raise host.Fail(
            "usage",
            "--min-frames is 1 or more (1 keeps a take of a still screen; the default 2 fails it)",
        )
    if not (0 < motion_timeout <= REC.MAX_MOTION_TIMEOUT):
        raise host.Fail(
            "usage",
            f"--motion-timeout must be in (0, {REC.MAX_MOTION_TIMEOUT:d}] app seconds",
        )
    owner_gone = None
    if getattr(
        a, "owner", None
    ):  # goru re-review finding 5: the take ends when the run that started it is gone
        try:
            owner_gone = REC.owner_lease(a.owner)
        except ValueError as e:
            raise host.Fail(
                "usage",
                str(e),
                next="frostline record DIR --background   (without --owner)",
            ) from e
    s = host.require_read(
        session if session is not None else host.live_session(), host.DEVICE
    )
    a.seconds = host.dur(duration, "--seconds", "s", n=host.session_time_scale(s))
    if expected := core_session or os.environ.get("FROSTLINE_RECORD_SESSION"):
        if expected != s.get("id"):
            raise host.Fail("permission", "The recording source session changed.")

    authorize = _take_authority(host, s, core_work)

    if a.raw and a.video:
        raise host.Fail(
            "usage",
            "--raw writes unencoded frames and --video encodes PNGs: drop --raw (PNG is the default; a 3x raw frame is 12.6 MB)",
        )
    interval_ms = host.record_interval_ms(a)
    native_rate = host.native_pacing_rate(s) if getattr(a, "native", False) else None
    out = Path(a.out).resolve()
    if any(
        os.path.lexists(out / x)
        for x in (
            "recorder.pid",
            "session.json",
            "recorder-identity.json",
            "recording-complete.json",
            "summary.json",
            "frames",
            "frames.raw",
            "frames.json",
        )
    ):
        raise host.Fail(
            "ownership", "recording evidence already exists; use a new output directory"
        )
    raw_out = getattr(a, "raw_out", None)
    stage = Path(raw_out) if raw_out and raw_out != a.out and not core_work else None
    scratch = host.R / "tmp" if native_rate or crop else None
    try:
        disk_use = REC.take_disk_use(out, scratch, stage)
    except OSError as e:
        raise host.Fail("permission", f"cannot check recording space: {e}") from e
    if core_work and a.max_mb is not None and not 1 <= a.max_mb <= REC.CORE_MAX_MB:
        raise host.Fail(
            "usage",
            f"--max-mb must be between 1 and {REC.CORE_MAX_MB:d} for core recordings",
        )
    REC.size_take(
        a,
        interval_ms,
        lambda: host.record_frame_mb(s, a, host.frames(s))[0],
        native_rate=native_rate,
        disk_use=disk_use,
        cap_mb=REC.CORE_MAX_MB
        if core_work
        else (REC.DEFAULT_MAX_MB if native_rate and default_duration else None),
    )
    assert a.max_mb is not None
    if crop and getattr(a, "native", False):
        a.quality = "full"
    stream_cfg, quality_note = host.record_stream(a)
    if (default_duration or getattr(a, "watch_window", False)) and a.native:
        frame_mb, _ = host.record_frame_mb(s, a, host.frames(s))
        max_s, _ = host.native_seconds_fit(
            a.max_mb, frame_mb, start_on_motion, rate=host.native_pacing_rate(s)
        )
        a.seconds = min(a.seconds, max_s or 0.001)
    elif getattr(a, "watch_window", False) and interval_ms:
        # d.watch at 1x: the window is what fits --max-mb, as at native scale (agent-checks r2, MEASURED on 4.37.16: 8 s at
        # 15 frames/s of 1.41 MB frames is 169 MB, over the watch's 96, so every 1x watch answered capture-start)
        frame_mb, _ = host.record_frame_mb(s, a, host.frames(s))
        a.seconds = watch_window_seconds(a.seconds, a.max_mb, frame_mb, interval_ms)
    fit = (
        host.record_fit(
            a,
            s,
            host.session_time_scale(s),
            host.frames(s),
            interval_ms,
            stream=stream_cfg,
        )
        if not os.environ.get("FROSTLINE_RECORD_WORKER")
        else None
    )
    if fit and fit.get("warning"):
        print(
            "frostline record: {}".format(fit["warning"]), file=sys.stderr, flush=True
        )
    host.slowmo_check(a, s)  # lab 4 L4-0197
    for path, copies in disk_use.items():
        try:
            free = REC._free_mb(path, strict=True)
        except OSError as e:
            raise host.Fail(
                "permission", f"cannot check recording space under {path}: {e}"
            ) from e
        needed = copies * a.max_mb + REC.DISK_RESERVE_MB
        if free < needed:
            budget = "--max-mb" if copies == 1 else f"{copies} × --max-mb"
            next_hint = (
                "frostline gc --dry-run, or a smaller --max-mb, or another directory"
            )
            if native_rate and (path == scratch or (path == out and copies == 2)):
                next_hint = "frostline gc --yes   (raw frames of a killed native take), then a smaller --max-mb or --scale 2"
            raise host.Fail(
                "disk",
                f"less than {budget} + 2 GB free under {path} ({free / 1e3:.1f} GB free, {needed / 1e3:.1f} GB needed)",
                next=next_hint,
            )
    host._stage_umask(out)
    if (
        a.video and not a.raw and not a.stop and not REC.ffmpeg()
    ):  # lab 4 L4-0189 (dogfood 4.34 #5): say so before recording
        print(
            f"frostline record: --video needs ffmpeg, which is not installed: {host.FFMPEG_INSTALL} (recording the frames only)",
            file=sys.stderr,
            flush=True,
        )
    try:
        out.mkdir(parents=True, exist_ok=True)
        probe = out / (f".frostline-write-{int(os.getpid()):d}")
        probe.write_bytes(b"")
        probe.unlink()
    except PermissionError:
        raise host.Fail(
            "permission",
            f"cannot write the recording into {out} (permission denied)",
            path=str(out),
            next="frostline record /tmp/take ...   (a directory you and Frostline can both write)",
        ) from None
    if (
        a.background
    ):  # the same command in its own session; --stop DIR (or DIR/stop) ends it
        raw = getattr(
            a, "raw_out", None
        )  # L4-0233: a member's recorder writes the service user's scratch, not the stage
        argv = [sys.executable, "-B", str(Path(host.entry_file).resolve())] + [
            str(out) if raw and x == raw else x
            for x in sys.argv[1:]
            if x != "--background"
        ]
        if default_duration:
            argv += ["--seconds", str(a.seconds)]
        if getattr(a, "max_mb_auto", None):
            argv += ["--max-mb", str(a.max_mb)]
        worker_env = dict(
            os.environ,
            FROSTLINE_RECORD_WORKER="1",
            FROSTLINE_RECORD_SESSION=s["id"],
        )
        if core_work:
            worker_env["FROSTLINE_CORE_IO_DIR"] = core_work
            worker_env["FROSTLINE_RECORD_INSTANCE"] = a.core_record_instance
        with open(out / "recorder.json", "wb") as record_log:
            # the worker's progress lines would land in recorder.json (its stdout): it reports through DIR/live.json only
            keep_scratch = True
            try:
                p = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=record_log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                    env=worker_env,
                )
            except (OSError, ValueError):
                keep_scratch = False
                raise
            finally:
                # An interrupted launch may already have a detached child.
                if keep_scratch and stage is not None and host.OUTS is not None:
                    host.OUTS.forget(a.out)
        # The worker publishes its own PID with the rest of the take identity.
        # A parent-created PID file would collide with repeat-start refusal.
        deadline = time.time() + 5
        while (
            time.time() < deadline
            and not (out / "frames.json").exists()
            and p.poll() is None
        ):
            if crop:
                if (out / "capture-ready").exists():
                    break
                time.sleep(0.05)
                continue
            if (
                (out / "frames").exists()
                or (out / "frames.raw").exists()
                or (out / "live.json").exists()
            ):
                break
            time.sleep(0.05)
        if crop and not (out / "capture-ready").exists():
            raise host.Fail(
                "capture-start",
                "region recorder did not become ready; stop this take to collect any evidence",
            )
        return {
            "ok": p.poll() is None,
            "pid": p.pid,
            "out": str(out),
            "stop": f"frostline record --stop {out}",
            "status": f"frostline record --status {out}   (frames written, last present age; also {out}/live.json)",
            "error": None
            if p.poll() is None
            else (out / "recorder.json").read_text()[-300:],
        }
    try:
        with (out / "recorder.pid").open("x") as pid_file:
            pid_file.write(str(os.getpid()))
    except FileExistsError:
        raise host.Fail(
            "ownership", "recording output was claimed; retain the original take"
        ) from None
    ident = host._record_identity(s, out)
    REC.publish_identity(out, ident)
    motion_required = bool(
        a.motion or a.slowmo or element is not None
    )  # lab 4 L4-0197: the layer export rides along with the frames
    motion_on = motion_required or (
        rect is not None and getattr(a, "watch_window", False)
    )
    if (a.strip or a.slowmo) and a.raw:
        raise host.Fail(
            "usage",
            "--strip reads PNG frames; drop --raw",
            next="frostline record DIR --slowmo N --strip",
        )
    if crop and motion_on and host._motion_state(s).exists():
        if motion_required:
            raise host.Fail(
                "busy",
                "the device already has a motion capture; finish it before the region take",
            )
        motion_on = False
    work = None
    frame_out = out
    if crop:
        (host.R / "tmp").mkdir(parents=True, exist_ok=True)
        work = tempfile.TemporaryDirectory(prefix="region-record-", dir=host.R / "tmp")
        frame_out = Path(work.name)
    if motion_on:
        if crop:
            try:
                host.motion_start(s, layers=1200, frames_cap=2400, mb=16)
            except host.Fail:
                if motion_required:
                    raise
                motion_on = False
        else:
            host.motion_start(s)
    progress = None  # lab 5 r6: one stderr line every 2 s (a --background worker and the MCP server read DIR/live.json)
    if not os.environ.get("FROSTLINE_RECORD_WORKER") and not getattr(a, "quiet", False):

        def progress(line: str) -> None:
            print(line, file=sys.stderr, flush=True)

    if getattr(
        a, "native", False
    ):  # lab 2 t131 (#678): DisplayHost renders every presented frame at the app's scale
        if region:
            raise host.Fail(
                "usage",
                "--region is not supported with --native",
                next="frostline record DIR --native --seconds 5",
            )
        raw_dir = (
            host.R / "tmp" / f"native-rec-{os.getpid()}-{int(time.time())}"
        )  # DisplayHost's write boundary (Landlock)
        try:
            (host.R / "tmp").mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise host.Fail(
                "permission",
                f"cannot use the state tmp dir for the native take: {e}",
                next="frostline doctor --host",
            ) from e
        nscale = 0 if a.scale == "native" else int(a.scale)

        def first_frame() -> (
            tuple[bytes, int, int, int | None]
        ):  # frame 0: the screen as it is, the same render as `screenshot --native` (not rotated: nor is the take)
            timeout = (
                2.0
                if host.USERS.multi_user()
                else 10.0 + 2.0 * host.session_time_scale(s)
            )
            rgba, w, h, info = host.native_frame(s, scale=nscale, timeout=timeout)
            return rgba, w, h, info.get("scale")

        rec = REC.NativeRecorder(
            host.frames(s),
            raw_dir,
            frame_out,
            a.seconds,
            scale=nscale,
            raw=a.raw,
            max_mb=a.max_mb,
            time_scale=host._record_time_scale(s),
            clock=lambda: host._record_clock(s),
            redact=redact,
            first_frame=first_frame,
            start_on_motion=start_on_motion,
            motion_timeout=motion_timeout,
            progress=progress,
            ended=host._take_ended(host.session_watch(s.get("id")), owner_gone),
            interval_ms=interval_ms,
            stream=stream_cfg,
            tree_changed=lambda since, until: host.record_tree_changed(s, since, until),
            authorize=authorize,
            **({"control_out": out} if crop else {}),
        )
    else:
        rec = REC.Recorder(
            host.frames(s),
            frame_out,
            a.seconds,
            region=region,
            raw=a.raw,
            max_mb=a.max_mb,
            size=host.screen_size(s),
            time_scale=host._record_time_scale(s),
            clock=lambda: host._record_clock(s),
            redact=redact,
            start_on_motion=start_on_motion,
            motion_timeout=motion_timeout,
            progress=progress,
            ended=host._take_ended(host.session_watch(s.get("id")), owner_gone),
            interval_ms=interval_ms,
            authorize=authorize,
            byte_limit=a.max_mb * 1_000_000 if core_work else None,
            **({"control_out": out} if crop else {}),
        )
    old = host.signal.signal(host.signal.SIGTERM, lambda *x: setattr(rec, "stop", True))
    old_int = host.signal.signal(
        host.signal.SIGINT, lambda *x: setattr(rec, "stop", True)
    )
    rate_hold = host._record_rate_hold(
        s, getattr(a, "adaptive_rate", False)
    )  # lane active-density r3
    try:
        authorize(wait=True)
        # active-density r7: a recording consumes every frame, so DisplayHost draws them while it runs. The lease is taken here,
        # where every recording passes (foreground, the --background worker, a region crop, diffsmoke's record_start), and not in
        # a wrapper only some callers use. --status, --stop and the --background parent returned above and take none.
        with host.pixel_lease(s):
            summ = rec.run()
        authorize(wait=True)
        summ["frame_rate"] = host._record_rate_end(s, rate_hold)
        if crop:
            import frostline_motion as MO

            export = None
            try:
                if motion_on:
                    motion_dir = frame_out / "motion"
                    motion_on = False
                    try:
                        host.motion_stop(s, motion_dir, max_mb=32, transient=True)
                        export = MO.Motion(motion_dir)
                    except (host.Fail, MO.MotionError):
                        if motion_required:
                            raise
                summ.update(
                    REGION.crop_take(
                        frame_out,
                        out,
                        element=element,
                        rect=rect,
                        export=export,
                        native=a.native,
                        summary=summ,
                    )
                )
            except (REGION.RegionError, MO.MotionError) as error:
                raise host.Fail(
                    getattr(error, "code", "tracking"), str(error)
                ) from error
            (out / "summary.json").write_text(json.dumps(redact(summ), indent=1))
    except host.Fail as error:
        if isinstance(rec, REC.NativeRecorder):
            rec._cleanup()
        if crop:
            _complete_failed_take(
                out, host, redact, {"kind": error.kind, "message": error.message}
            )
        raise
    except ValueError as e:
        raise host.Fail("usage", str(e)) from e
    except REC.SessionEndedEmpty as e:
        msg = "nothing was captured: the device session ended ({}) before the first frame was kept".format(
            e.info["reason"]
        )
        # a background take has no caller waiting: its verdict is its summary, which `record --stop` returns
        _complete_failed_take(
            out,
            host,
            redact,
            {"kind": "session-ended", "message": msg},
            ended_by="session-ended",
            session_ended=e.info,
        )
        raise host.Fail(
            "session-ended",
            msg,
            session_ended=e.info,
            next=host.NEXT_BY_KIND["session-ended"],
        ) from e
    except REC.NoFirstFrame as e:
        kind = "no-first-frame"
        message = str(e)
        next_hint = host.NEXT_BY_KIND[kind]
        _complete_failed_take(
            out,
            host,
            redact,
            {"kind": kind, "message": message, "next": next_hint},
        )
        raise host.Fail(kind, message, next=next_hint) from e
    except REC.NativeUnsupported as e:
        raise host.Fail(
            "unsupported",
            str(e),
            next="frostline update   (record --native needs a kit with the native recorder, #678)",
        ) from e
    finally:
        host.signal.signal(host.signal.SIGTERM, old)
        host.signal.signal(host.signal.SIGINT, old_int)
        if rate_hold.get("marker"):
            with contextlib.suppress(OSError):
                os.unlink(rate_hold["marker"])
        if work is not None:
            if motion_on:
                with contextlib.suppress(host.Fail, OSError):
                    host.motion_stop(s, frame_out / "motion", max_mb=32, transient=True)
            work.cleanup()
    # lab 5 r6 (plan part C, audit row 6): a take in which nothing moved is a failure, said in one sentence, with the take kept.
    # Before, `record` returned ok with one frame (or, --native, "unsupported") and the caller found out at the encode.
    failure = None
    if (
        summ.get("ended_by") == "session-ended"
    ):  # cut short, not still: the take returns what it kept and says why it is short
        summ.update(REC.session_ended_note(summ))
    elif summ.get("frames", summ.get("kept", 0)) < min_frames or (
        summ.get("still") and min_frames > 1
    ):
        waited = bool(
            start_on_motion and not (summ.get("start") or {}).get("motion_seen")
        )
        n = host.session_time_scale(s)
        if summ.get("still"):
            msg = REC.still_message(
                motion_timeout if waited else summ.get("seconds") or a.seconds,
                n,
                summ.get("frames", 0),
                waited,
            )
        else:
            msg = f"the take has {int(summ.get('frames', 0)):d} frames, fewer than --min-frames {int(min_frames):d}"
        failure = {"kind": "still", "message": msg}
        summ["failure"] = failure
        (out / "summary.json").write_text(json.dumps(redact(summ), indent=1))
    if quality_note:
        summ["quality_note"] = quality_note
    if a.video and not a.raw and not failure and not summ.get("video_live"):
        ad = None
        if not a.no_audio:  # lab 4 L4-0155: the device audio capture (lab 2 C109), when the session has one
            import frostline_audio as FA

            ad = FA.find(s.get("frames"), s.get("run"))
        summ.update(
            REC.encode(
                out,
                None if a.scale == "native" else int(a.scale),
                summ["scale"],
                audio_dir=ad,
                redact=redact,
                video_format=video_format,
                trim_idle=trim_idle,
            )
        )
        summ["video_wanted"] = True
        if summ.get("encode_status") == "unavailable":  # lab 4 L4-0189: name the fix
            summ["why"] = (
                f"ffmpeg is not installed. The frames and frames.ffconcat are kept. To encode video.{video_format}, install ffmpeg."
            )
            summ["next"] = host.FFMPEG_INSTALL
        (out / "summary.json").write_text(json.dumps(redact(summ), indent=1))
    elif a.scale not in ("native", str(summ["scale"])):
        summ["scale_note"] = (
            f"frames are native {int(summ['scale']):d}x; --scale {a.scale!s} applies to --video (nearest neighbour), native {a.scale!s}x needs DisplayHost phase 2"
        )
    if motion_on or a.strip:
        a.strip = a.strip or bool(a.slowmo)
        host.record_extras(a, s, out, summ, motion_on)
        (out / "summary.json").write_text(json.dumps(redact(summ), indent=1))
    if summ["clock"] == "observed":
        summ["note"] = (
            "this kit has no present record (FRAMES/display.present): times are when each frame was first seen, presented frames uncounted"
        )
    REC.complete_identity(out)
    host._record_publish_receipt(out)
    if failure:
        return dict(
            summ,
            ok=False,
            error=failure["kind"],
            message=failure["message"],
            next=host.NEXT_BY_KIND[failure["kind"]],
            out=str(out),
        )
    return dict(
        summ,
        ok=not summ.get("error")
        and summ.get("encode_status") != "failed"
        and summ["kept"] > 0,
        out=str(out),
    )


def motion(a: MotionArgs | argparse.Namespace, host: Host) -> Result:
    """lab 4 L4-0197: per-element motion from the app's per-frame layer export (frostline_motion.py). The readers read a private, checked copy of
    the folder the caller names (_read_copy)"""
    if isinstance(a, MotionArgs):
        a = argparse.Namespace(**asdict(a))
    if a.action in ("start", "stop", "status") or not getattr(a, "dir", None):
        return _cmd_motion(host, a)
    with host._read_copy(a.dir) as copy:
        original = a.dir
        a.dir = copy
        try:
            return host._unmask(_cmd_motion(host, a), copy, original)
        except host.Fail as f:
            raise host.Fail(
                f.kind,
                f.message.replace(copy, str(original)),
                **{k: host._unmask(v, copy, original) for k, v in f.extra.items()},
            ) from f
        finally:
            a.dir = original


def _motion_dir(host: Host, a: MotionArgs | argparse.Namespace) -> str:
    directory = getattr(a, "dir", None)
    if directory:
        # lab 5 r6 (dogfood 1 item 14): a recording directory (record --motion / --slowmo) keeps its export in DIR/motion;
        # `motion list TAKE` now reads it instead of "no motion export in TAKE"
        d = Path(directory)
        if (
            not (d / "motion.jsonl").exists()
            and (d / "motion" / "motion.jsonl").exists()
        ):
            return str(d / "motion")
        return directory
    try:
        d = json.loads((host.STATE / host.MOTION_LAST).read_text())["dir"]
        if Path(d).is_dir():
            return d
    except (OSError, ValueError, KeyError):
        pass
    s = host.read_session()
    if (
        s
        and s.get("frames")
        and (Path(s["frames"]) / "frostline-motion.jsonl").exists()
    ):
        return s["frames"]  # a live export, read in place
    raise host.Fail(
        "usage",
        "no motion export: name its directory",
        next="frostline motion start ... frostline motion stop /tmp/motion",
    )


def _cmd_motion(host: Host, a: MotionArgs | argparse.Namespace) -> Result:
    import frostline_motion as M

    act = a.action
    if act == "start":
        s = host.live_session()
        r = host.motion_start(s, a.layers, a.frames, a.mb)
        return {
            "ok": True,
            "on": True,
            "t_start": r.get("t_start"),
            "time_scale": host.session_time_scale(s),
            "next": "do the interaction, then: frostline motion stop /tmp/motion",
        }
    if act == "stop":
        s = host.live_session()
        if not a.dir:
            raise host.Fail(
                "usage",
                "motion stop DIR: where to write the export",
                next="frostline motion stop /tmp/motion",
            )
        return host.motion_stop(s, a.dir, a.max_mb)
    if act == "status":
        s = host.live_session()
        r = host.text_cmd(s, "motion", "status")
        return dict(
            {
                k: v
                for k, v in r.items()
                if k not in ("n", "verb", "queued_ms", "run_ms")
            },
            ok=r.get("status") == "ok",
        )
    d = _motion_dir(host, a)
    try:
        mo = M.Motion(d)
        if act == "list":
            return {
                "ok": True,
                "dir": str(d),
                "frames": len(mo.frames),
                "span_s": M.span_s(mo),
                "moved": M.moved(mo, a.top),
                "layers": len(mo.layers),
            }
        if act == "stutter":
            lid = M.resolve(mo, a.element) if a.element else None
            r = M.stutter(
                mo, lid, period_s=(1.0 / a.target_fps) if a.target_fps else None
            )
            return dict(r, ok=True, dir=str(d), hitch_count=len(r["hitches"]))
        lid = M.resolve(mo, a.element)
        if act == "timeline":
            rows = M.timeline(mo, lid, max(1, a.every))
            keep = a.fields.split(",") if a.fields else None
            if keep:
                rows = [
                    {k: v for k, v in r.items() if k in keep or k == "t"} for r in rows
                ]
            return {
                "ok": True,
                "dir": str(d),
                "element": mo.describe(lid),
                "time_base": "s from motion start (app clock)",
                "samples": len(rows),
                "timeline": rows,
            }
        if act == "analyze":
            chans = a.channel.split(",") if a.channel else None
            moves = M.analyze(mo, lid, chans)
            out = {
                "ok": True,
                "dir": str(d),
                "element": mo.describe(lid),
                "moves": moves,
            }
            if not moves:
                out["note"] = "this element did not move in the export"
                out["next"] = f"frostline motion list {d}"
            if a.plot and moves:
                pick = max(
                    moves,
                    key=lambda m: (
                        abs(m["to"] - m["from"])
                        * (1 if m["channel"] in ("cx", "cy", "w", "h") else 300)
                    ),
                )
                try:
                    out["plot"] = M.plot(mo, lid, pick, a.plot)
                except PermissionError:
                    raise host.Fail(
                        "permission",
                        f"cannot write {a.plot}",
                        next="--plot /tmp/curve.png",
                    ) from None
            return out
    except M.MotionError as e:
        raise host.Fail(
            "not-found" if "no element" in str(e) or "no layer" in str(e) else "usage",
            str(e),
            next=f"frostline motion list {d}   (what moved, with labels and ids)",
        ) from e
    raise host.Fail(
        "usage", "motion start|stop DIR|status|list|timeline|analyze|stutter"
    )
