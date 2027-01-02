"""CLI declarations and effects for capture."""

import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

import frostline_errors as ERR
import frostline_fingers as FINGERS

from . import up_plan as plan
from .host import Host
from .schema import Result
from .specs import RECORD as RECORD
from .specs import RecordArgs as RecordArgs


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


def _ended_at_start(said: str, code: int) -> tuple[str, str, dict[str, ERR.Step]]:
    """Why a detached recorder ended at its start: class, words and next step, from what it printed (SAID, the take's recorder.json)
    and its exit CODE. Its own answer is a JSON line; its start check and the interpreter print a plain one."""
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    for line in reversed(lines):
        try:
            answer = json.loads(line)
        except ValueError:
            continue
        if isinstance(answer, dict) and answer.get("message"):
            kind, following = answer.get("error"), ERR.step_of(answer)
            return (
                kind if kind in ERR.ERROR_CLASSES else "capture-start",
                str(answer["message"]),
                {"next": following} if following else {},
            )
    how = f"signal {-code}" if code < 0 else f"exit {code}"
    words = lines[-1][-300:] if lines else "it printed nothing"
    return "capture-start", f"the recorder ended at its start ({how}): {words}", {}


def record(
    a: RecordArgs | argparse.Namespace,
    host: Host,
    *,
    session: dict | None = None,
    redact: Callable[[dict], dict] = lambda value: value,
) -> Result:
    """One take's capture (frostline_record.py): in this process, or detached by `_record-capture start`. The verb is the Go core's."""
    if isinstance(a, RecordArgs):
        a = argparse.Namespace(**asdict(a))
    import frostline_record as REC

    work = getattr(a, "core_record_work", None)
    lease = contextlib.nullcontext()
    # the take's worker, or a take run inside the call: it holds the take's lease while it writes
    if work and not a.background:
        worker = os.environ.get("FROSTLINE_RECORD_WORKER")
        if worker and (
            not a.core_record_instance
            or a.core_record_instance != os.environ.get("FROSTLINE_RECORD_INSTANCE")
            or not a.core_record_session
            or a.core_record_session != os.environ.get("FROSTLINE_RECORD_SESSION")
        ):
            raise host.Fail("permission", "The deferred recording instance changed.")
        bound = (work, a.core_record_instance, a.core_record_session)
        lease = REC.core_worker_lease(*bound)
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
        if core_work and (host.read_session_raw() or {}).get("id") != session.get("id"):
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
    try:  # a switch whose recorder was killed keeps the device writing raw frames: whoever looks first removes it
        _s0 = host.read_session()
        if _s0 and _s0.get("frames"):
            REC.reap_switch(host.frames(_s0), own_pid=os.getpid())
    except Exception:  # noqa: BLE001 - advisory
        pass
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
    # The words' own checks (the host cap on --seconds, the options that exclude each other, --scale, --min-frames and the
    # bounds) are the Go verb's: this step is asked only for a take it has judged.
    region = [int(float(v)) for v in a.region.split(",")] if a.region else None
    default_duration = a.seconds is None
    duration = 10.0 if default_duration else a.seconds
    min_frames = getattr(
        a, "min_frames", 1
    )  # the CLI default too: a still take is kept (--min-frames 2 asks for motion)
    start_on_motion, motion_timeout = (
        getattr(a, "start_on_motion", False),
        REC.MOTION_TIMEOUT,
    )
    touches = getattr(a, "touches", False)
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
                next=host.ERR.Step(
                    hint="repeat the call without --owner: --background alone keeps the take until --stop"
                ),
            ) from e
    s = session if session is not None else host.live_session()
    a.seconds = host.dur(duration, "--seconds", "s", n=host.session_time_scale(s))
    if expected := core_session or os.environ.get("FROSTLINE_RECORD_SESSION"):
        if expected != s.get("id"):
            raise host.Fail("permission", "The recording source session changed.")

    authorize = _take_authority(host, s, core_work)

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
    scratch = host.R / "tmp" if native_rate or crop else None
    try:
        disk_use = REC.take_disk_use(out, scratch)
    except OSError as e:
        raise host.Fail("permission", f"cannot check recording space: {e}") from e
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
    if default_duration and a.native:
        frame_mb, _ = host.record_frame_mb(s, a, host.frames(s))
        max_s, _ = host.native_seconds_fit(
            a.max_mb, frame_mb, start_on_motion, rate=host.native_pacing_rate(s)
        )
        a.seconds = min(a.seconds, max_s or 0.001)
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
    # lab 4 L4-0197: the layer export rides along with the frames (a region, by element or rect, is tracked with it)
    motion_on = bool(a.layers or a.slowmo or crop)
    if a.background and motion_on:  # the worker claims: refuse busy here
        host.motion_busy(s)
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
            smaller = "or record again with a smaller --max-mb or into another folder"
            if native_rate and (path == scratch or (path == out and copies == 2)):
                smaller = "it counts the raw frames of a killed native take too; or record again with a smaller --max-mb or --scale 2"
            raise host.Fail(
                "disk",
                f"less than {budget} + 2 GB free under {path} ({free / 1e3:.1f} GB free, {needed / 1e3:.1f} GB needed)",
                next=host.ERR.Step(
                    "gc", "--dry-run", hint=f"what can be removed; {smaller}"
                ),
            )
    if (
        a.video and not REC.ffmpeg()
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
            next=host.ERR.Step(
                hint="record into a folder that you and Frostline can both write, for example /tmp/take"
            ),
        ) from None
    if (
        a.background
    ):  # the same command in its own session; --stop DIR (or DIR/stop) ends it
        # the worker is this step again, in its own session, with the words the take was judged on and the sizes it was given
        words: list[str] = list(getattr(a, "core_record_words", ()))
        if default_duration:
            words += ["--seconds", str(a.seconds)]
        if getattr(a, "max_mb_auto", None):
            words += ["--max-mb", str(a.max_mb)]
        step = sys.argv.index("_record-capture") if "_record-capture" in sys.argv else 1
        entry = sys.argv[1:step]  # the global flags the step was given
        cli = [sys.executable, "-B", str(Path(host.entry_file).resolve())]
        argv = [*cli, *entry, "_record-capture", "run", "--argv", json.dumps(words)]
        import frostline_guard as G

        if lost := G.lost_groups():  # the recorder would refuse itself (worker_problem)
            raise host.Fail(
                "permission",
                "the recorder cannot start: your account was taken out of a group while Frostline's service ran, and the service "
                f"still holds it (group {', '.join(map(str, lost))})",
                next=host.ERR.Step(
                    "--user",
                    "restart",
                    "frostline-core",
                    program="systemctl",
                    hint="your devices stay up; then record again",
                ),
            )
        worker_env = G.worker_env(  # a worker of its own: dumpable, holding only its take (frostline_guard)
            "record",
            dict(
                os.environ,
                FROSTLINE_RECORD_WORKER="1",
                FROSTLINE_RECORD_SESSION=s["id"],
            ),
        )
        if core_work:
            worker_env["FROSTLINE_CORE_IO_DIR"] = core_work
            worker_env["FROSTLINE_RECORD_INSTANCE"] = a.core_record_instance
        with open(out / "recorder.json", "wb") as record_log:
            # the worker's progress lines would land in recorder.json (its stdout): it reports through DIR/live.json only
            p = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=record_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
                env=worker_env,
            )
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
        # it ended already: a short take is whole (exit 0), else the reason is in what it printed and nowhere else
        if code := p.poll():
            said = (out / "recorder.json").read_text(errors="replace")
            kind, message, extra = _ended_at_start(said, code)
            raise host.Fail(kind, message, **extra)
        if crop and not (out / "capture-ready").exists():
            raise host.Fail(
                "capture-start",
                "region recorder did not become ready; stop this take to collect any evidence",
            )
        return {
            "ok": True,
            "pid": p.pid,
            "out": str(out),
            "stop": f"frostline record --stop {shlex.quote(str(out))}",
            "status": f"frostline record --status {shlex.quote(str(out))}   (frames written, last present age; also {out}/live.json)",
            "error": None,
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
    work = None
    frame_out = out
    if crop:
        (host.R / "tmp").mkdir(parents=True, exist_ok=True)
        work = tempfile.TemporaryDirectory(prefix="region-record-", dir=host.R / "tmp")
        frame_out = Path(work.name)
    if motion_on:
        host.motion_start(
            s, **({"layers": 1200, "frames_cap": 2400, "mb": 16} if crop else {})
        )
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
                next=host.ERR.Step(
                    hint="repeat the call without --region: a native take is the whole screen"
                ),
            )
        # SEC-2525 A1: DisplayHost (inside the guest's Landlock domain) writes the take in <write root>/native, which the launch makes and
        # grants (R/tmp no longer is); the recorder reaches it only by descriptor (frostline_record.TakeDir)
        raw_dir = (
            host.guest_root(host.frames(s))
            / "native"
            / f"native-rec-{os.getpid()}-{int(time.time())}"
        )
        nscale = 0 if a.scale == "native" else int(a.scale)

        def first_frame() -> (
            tuple[bytes, int, int, int | None]
        ):  # frame 0: the screen as it is, the same render as `screenshot --native` (not rotated: nor is the take)
            timeout = 10.0 + 2.0 * host.session_time_scale(s)
            rgba, w, h, info = host.native_frame(s, scale=nscale, timeout=timeout)
            return rgba, w, h, info.get("scale")

        rec = REC.NativeRecorder(
            host.frames(s),
            raw_dir,
            frame_out,
            a.seconds,
            scale=nscale,
            max_mb=a.max_mb,
            time_scale=host._record_time_scale(s),
            clock=lambda: host._record_clock(s),
            conditions=lambda: host.device_conditions(s),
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
            max_mb=a.max_mb,
            size=host.screen_size(s),
            two=host.DEV.device_screens(s, devices=host._devices_dir()),
            time_scale=host._record_time_scale(s),
            clock=lambda: host._record_clock(s),
            conditions=lambda: host.device_conditions(s),
            redact=redact,
            start_on_motion=start_on_motion,
            motion_timeout=motion_timeout,
            progress=progress,
            ended=host._take_ended(host.session_watch(s.get("id")), owner_gone),
            interval_ms=interval_ms,
            authorize=authorize,
            byte_limit=a.max_mb * 1_000_000 if core_work else None,
            max_frames=REC.held_frames(core_work),
            **({"control_out": out} if crop else {}),
        )
    old = host.signal.signal(host.signal.SIGTERM, lambda *x: setattr(rec, "stop", True))
    old_int = host.signal.signal(
        host.signal.SIGINT, lambda *x: setattr(rec, "stop", True)
    )
    try:
        authorize(wait=True)
        # active-density r7: a recording consumes every frame, so DisplayHost draws them while it runs. The lease is taken here,
        # where every recording passes (foreground, the --background worker, a region crop, diffsmoke's record_start), and not in
        # a wrapper only some callers use. --status, --stop and the --background parent returned above and take none.
        with (
            (
                FINGERS.Watch(host.frames(s)) if touches else contextlib.nullcontext()
            ) as fingers,
            host.pixel_lease(s),
        ):
            summ = rec.run()
        authorize(wait=True)
        if crop:
            import frostline_motion as MO

            export = None
            try:
                motion_dir = frame_out / "motion"
                if motion_on:
                    motion_on = False
                    host.motion_stop(s, motion_dir, max_mb=32, transient=True)
                    export = MO.Motion(motion_dir)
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
                if (
                    a.layers and export is not None
                ):  # the region's layer export is the take's too (d.record's analyze)
                    shutil.move(motion_dir, out / "motion")
                    summ["motion"] = {
                        "dir": str(out / "motion"),
                        "frames": len(export.frames),
                        "moved": MO.moved(export, 6),
                    }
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
        step = host.NEXT_BY_KIND[kind]
        _complete_failed_take(
            out,
            host,
            redact,
            {"kind": kind, "message": message, **step.said(host.DEVICE)},
        )
        raise host.Fail(kind, message, next=step) from e
    except REC.NativeUnsupported as e:
        raise host.Fail(
            "unsupported",
            str(e),
            next=host.ERR.update_step(
                "record --native needs a kit with the native recorder; without --native this kit records too"
            ),
        ) from e
    finally:
        host.signal.signal(host.signal.SIGTERM, old)
        host.signal.signal(host.signal.SIGINT, old_int)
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
    if navigation := plan.navigation(s.get("variant")):
        summ["navigation"] = navigation
        (out / "summary.json").write_text(json.dumps(redact(summ), indent=1))
    if quality_note:
        summ["quality_note"] = quality_note
    if a.video and not failure and not summ.get("video_live"):
        import frostline_audio as FA  # lab 4 L4-0155: the device audio capture (lab 2 C109), when the session has one

        ad = FA.find(s.get("frames"), s.get("run"))
        summ.update(
            REC.encode(
                out,
                None if a.scale == "native" else int(a.scale),
                summ["scale"],
                audio_dir=ad,
                redact=redact,
            )
        )
        summ["video_wanted"] = True
        if summ.get("encode_status") == "unavailable":  # lab 4 L4-0189: name the fix
            summ["why"] = (
                "ffmpeg is not installed. The frames and frames.ffconcat are kept. To encode video.mp4, install ffmpeg."
            )
            summ.update(
                host.ERR.Step("apt", "install", "ffmpeg", program="sudo").said()
            )
        (out / "summary.json").write_text(json.dumps(redact(summ), indent=1))
    if fingers and summ.get("video"):
        fj = json.loads((out / "frames.json").read_text())
        origin = int(fj.get("origin_ns") or 0)
        zero = getattr(rec, "video_zero_ns", None) or origin
        summ["fingers"] = FINGERS.draw(
            out,
            fingers.touches,
            zero,
            (origin - zero) / 1e9 + float(fj.get("window_ms") or 0) / 1e3,
            float(summ.get("video_scale") or summ["scale"]),
            REC,
            redact,
        )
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
    if failure:
        return dict(
            summ,
            ok=False,
            error=failure["kind"],
            message=failure["message"],
            out=str(out),
            **host.NEXT_BY_KIND[failure["kind"]].said(host.DEVICE),
        )
    return dict(
        summ,
        ok=not summ.get("error")
        and summ.get("encode_status") != "failed"
        and summ["kept"] > 0,
        out=str(out),
    )
