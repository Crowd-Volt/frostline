"""Observe the real stopped VM fixture with host Linux reads; never supply fixture results."""

import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
import threading
import time


class _Iovec(ctypes.Structure):
    _fields_ = [("iov_base", ctypes.c_void_p), ("iov_len", ctypes.c_size_t)]


class GuardObserver:
    """Install once before runner.main; verify each execution after it completes.

    One thread per actual mldr execution waits at most 20 seconds. It performs
    two one-byte process_vm_readv calls and resumes only through the pidfd
    acquired immediately after the real Popen. No launch arguments, environment
    values, process limits, or fixture bytes are changed.
    """

    TIMEOUT = 20.0
    POLL_INTERVAL = 0.025
    JOIN_SLACK = 2.0
    CPU = 5
    MAX_STDOUT = 4 * 1024 * 1024
    MAX_MAPS = 8 * 1024 * 1024
    MAX_EXE = 4 * 1024 * 1024
    GUARD_SIZE = 12288
    GUARD_NAME = "[anon:darling-vm-max-none]"

    def __init__(self):
        self._source = Path(__file__).resolve()
        self._source_sha = self._sha(self._source, self.MAX_STDOUT)
        self._jobs = {}
        self._lock = threading.Lock()
        self._runner = None
        self._original_popen = None

    @staticmethod
    def _read(path, limit):
        with open(path, "rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise RuntimeError(f"bounded read exceeded {limit} bytes: {path}")
        return data

    @classmethod
    def _sha(cls, path, limit):
        return hashlib.sha256(cls._read(path, limit)).hexdigest()

    @staticmethod
    def _error(exc):
        return {"type": type(exc).__name__, "message": str(exc)}

    @staticmethod
    def _target(argv):
        # Frozen runner suffix: mldr, Mach-O fixture, CPU, nonce. Requiring that
        # position excludes compiler -o .../mldr and server invocations.
        if not isinstance(argv, list) or len(argv) < 4:
            return None
        if not isinstance(argv[-4], str) or not argv[-4].endswith("/mldr"):
            return None
        if not isinstance(argv[-1], str) or not re.fullmatch(r"[0-9a-f]{16}", argv[-1]):
            return None
        if str(argv[-2]) not in ("4", "5"):
            return None
        return {"argv": list(argv), "mldr": str(Path(argv[-4]).resolve()),
                "nonce": argv[-1]}

    @staticmethod
    def _stat_identity(path):
        stat = os.stat(path)
        return {"device": stat.st_dev, "inode": stat.st_ino,
                "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}

    @classmethod
    def _snapshot(cls, pid):
        def stat_fields():
            text = cls._read(f"/proc/{pid}/stat", 16384).decode()
            fields = text[text.rfind(")") + 2:].split()
            if len(fields) <= 19:
                raise RuntimeError("incomplete native process stat")
            return fields[0], int(fields[19])

        state, starttime = stat_fields()
        exe = {"path": os.readlink(f"/proc/{pid}/exe"),
               **cls._stat_identity(f"/proc/{pid}/exe")}
        status = cls._read(f"/proc/{pid}/status", 65536).decode()
        wanted = {"State", "Pid", "Tgid", "PPid", "TracerPid", "Threads",
                  "Cpus_allowed_list", "VmRSS", "VmHWM", "VmSize", "SigBlk"}
        status_fields = {}
        for line in status.splitlines():
            key, separator, value = line.partition(":")
            if separator and key in wanted:
                status_fields[key] = value.strip()
        final_state, final_starttime = stat_fields()
        if final_starttime != starttime:
            raise RuntimeError("native process identity changed during snapshot")
        return {"pid": pid, "starttime_ticks": starttime, "state": final_state,
                "first_state": state, "exe": exe, "status": status_fields}

    @staticmethod
    def _matches(job, snapshot, stopped=False):
        if job.get("starttime") != snapshot["starttime_ticks"]:
            return False
        expected = job.get("expected_exe")
        actual = snapshot["exe"]
        if not expected or actual["path"] != job["target"]["mldr"]:
            return False
        if any(actual[key] != expected[key] for key in expected):
            return False
        return not stopped or (snapshot["state"] == "T"
                               and snapshot["status"].get("State", "").startswith("T"))

    def install(self, runner):
        if self._runner is not None:
            if runner is self._runner:
                return self
            raise RuntimeError("GuardObserver is already installed on another runner")
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            raise RuntimeError("pidfd_open and pidfd_send_signal are required before launch")
        if getattr(runner.subprocess.Popen, "_guard_observer", None) is not None:
            raise RuntimeError("the runner already has a GuardObserver")
        self._runner = runner
        self._original_popen = runner.subprocess.Popen

        def popen(*args, **kwargs):
            argv = args[0] if args else kwargs.get("args")
            target = self._target(argv)
            child = self._original_popen(*args, **kwargs)
            if target is None:
                return child
            # First host operation after the real target Popen: bind its kernel
            # identity before returning it to the frozen runner's wait logic.
            pidfd = None
            setup_errors = []
            try:
                pidfd = os.pidfd_open(child.pid, 0)
            except Exception as exc:
                setup_errors.append(self._error(exc))
            started = time.monotonic()
            job = {"child": child, "pidfd": pidfd, "target": target,
                   "started": started, "deadline": started + self.TIMEOUT,
                   "setup_errors": setup_errors, "thread": None, "proof_path": None,
                   "source_before": self._source_sha, "stdout_snapshot": None}
            try:
                job["starttime"] = self._snapshot(child.pid)["starttime_ticks"]
                job["expected_exe"] = self._stat_identity(target["mldr"])
                output = kwargs.get("stdout")
                name = getattr(output, "name", None)
                if not isinstance(name, (str, os.PathLike)):
                    raise RuntimeError("target stdout must be a named fresh-run file")
                stdout = Path(name).resolve()
                if not re.fullmatch(r"execute(?:-\d+)?\.stdout", stdout.name):
                    raise RuntimeError("unexpected frozen-runner stdout filename")
                job["stdout_path"] = stdout
                job["stdout_identity"] = self._stat_identity(stdout)
                # One execution uses the run root. Further frozen executions
                # get separate files without replacing the first proof.
                evidence = stdout.parent if stdout.stem == "execute" else (
                    stdout.parent / (stdout.stem + ".guard-observer"))
                if evidence != stdout.parent:
                    evidence.mkdir(mode=0o700, exist_ok=False)
                job["directory"] = evidence
                job["proof_path"] = evidence / "guard-observation.json"
            except Exception as exc:
                setup_errors.append(self._error(exc))
            with self._lock:
                self._jobs.setdefault(target["nonce"], []).append(job)
            try:
                thread = threading.Thread(target=self._observe, args=(job,),
                                          name="guard-observer-" + target["nonce"], daemon=True)
                job["thread"] = thread
                thread.start()
            except Exception as exc:
                # If a host thread cannot be created, still perform bounded
                # cleanup before giving the actual child back to runner.wait.
                # This is a failed observation, never a synchronous proof or
                # a change to the caller thread's CPU affinity.
                job["thread"] = None
                job["fatal_error"] = self._error(exc)
                cleanup = {}
                try:
                    self._resume(job, cleanup)
                except Exception as cleanup_error:
                    cleanup["error"] = self._error(cleanup_error)
                finally:
                    job["thread_start_cleanup"] = cleanup
                    if pidfd is not None:
                        try:
                            os.close(pidfd)
                        except Exception as close_error:
                            cleanup["close_error"] = self._error(close_error)
                        job["pidfd"] = None
            return child

        popen._guard_observer = self
        runner.subprocess.Popen = popen
        return self

    @staticmethod
    def _fields(text, prefix, nonce):
        rows = []
        for line in text.splitlines():
            if not line.startswith(prefix + " "):
                continue
            fields = {}
            for part in line.split()[1:]:
                key, separator, value = part.partition("=")
                if not separator or key in fields:
                    raise RuntimeError("malformed or duplicate fixture field")
                fields[key] = value
            if fields.get("nonce") == nonce:
                rows.append(fields)
        return rows

    @staticmethod
    def _hex(value):
        if not re.fullmatch(r"(?:0x)?[0-9a-fA-F]{1,16}", value):
            raise RuntimeError("fixture address is not an unsigned 64-bit hexadecimal value")
        return int(value, 16)

    def _stdout(self, job):
        path = job["stdout_path"]
        identity = self._stat_identity(path)
        if any(identity[key] != job["stdout_identity"][key] for key in ("device", "inode")):
            raise RuntimeError("fresh-run stdout inode changed")
        return self._read(path, self.MAX_STDOUT)

    def _markers(self, text, nonce):
        observes = self._fields(text, "vm-range-guard-observe", nonce)
        guards = self._fields(text, "vm-range-guard", nonce)
        allocations = [row for row in self._fields(text, "vm-range-allocation", nonce)
                       if row.get("case") == "0"]
        if len(observes) != 1 or len(guards) != 1 or len(allocations) != 1:
            raise RuntimeError("missing or duplicate nonce-bound guard/case0 markers")
        observe, guard, control = observes[0], guards[0], allocations[0]
        if observe.get("size") != str(self.GUARD_SIZE) or guard.get("size") != str(self.GUARD_SIZE):
            raise RuntimeError("guard observation must cover exactly three 4 KiB pages")
        address = self._hex(observe.get("address", ""))
        if guard.get("kr") != "0" or self._hex(guard.get("address", "")) != address:
            raise RuntimeError("guard marker does not match the successful Mach result")
        if not (0x100000000 <= address < 0x800000000000
                and address + self.GUARD_SIZE <= 0x800000000000 and address % 4096 == 0):
            raise RuntimeError("guard span is outside the full Darwin address window")
        if control.get("kr") != "0" or control.get("api") != "allocate":
            raise RuntimeError("case0 must be a successful genuine allocate call")
        control_address = self._hex(control.get("address", ""))
        if address <= control_address < address + self.GUARD_SIZE:
            raise RuntimeError("readable control aliases the guard")
        # Preserve and cross-check the emitted order, rather than accepting
        # markers appended independently after the observation request.
        lines = text.splitlines()
        prefixes = [f"vm-range-allocation nonce={nonce} case=0 ",
                    f"vm-range-guard nonce={nonce} ",
                    f"vm-range-guard-observe nonce={nonce} "]
        indices = [next(i for i, line in enumerate(lines) if line.startswith(prefix))
                   for prefix in prefixes]
        if indices != sorted(indices) or len(set(indices)) != 3:
            raise RuntimeError("fixture observation markers are out of order")
        return {"guard_address": address, "guard_size": self.GUARD_SIZE,
                "control_address": control_address, "guard_row": guard,
                "control_row": control, "observe_row": observe}

    def _wait(self, job):
        nonce = job["target"]["nonce"]
        while time.monotonic() < job["deadline"]:
            if job["child"].poll() is not None:
                raise RuntimeError("native execution exited before its guard observation stop")
            snapshot = self._snapshot(job["child"].pid)
            if job.get("starttime") != snapshot["starttime_ticks"]:
                raise RuntimeError("native PID starttime changed")
            if self._matches(job, snapshot, stopped=True):
                data = self._stdout(job)
                text = data.decode("utf-8")
                if self._fields(text, "vm-range-guard-observe", nonce):
                    markers = self._markers(text, nonce)
                    job["stdout_snapshot"] = data
                    return snapshot, markers
            time.sleep(min(self.POLL_INTERVAL, max(0.0, job["deadline"] - time.monotonic())))
        raise TimeoutError("no exact nonce-bound native guard stop within 20 seconds")

    @staticmethod
    def _maps(text):
        rows = []
        for line in text.splitlines():
            fields = line.split(None, 5)
            if len(fields) < 5:
                raise RuntimeError("malformed native maps row")
            start, end = (int(value, 16) for value in fields[0].split("-", 1))
            rows.append({"start": start, "end": end, "permissions": fields[1],
                         "offset": fields[2], "device": fields[3], "inode": int(fields[4]),
                         "name": fields[5] if len(fields) == 6 else "", "raw": line})
        return rows

    def _guard_coverage(self, rows, start, size):
        cursor, end = start, start + size
        coverage = []
        for row in rows:
            if row["end"] <= cursor:
                continue
            if row["start"] >= end:
                break
            if row["start"] > cursor:
                raise RuntimeError("guard contains an unmapped hole")
            if (row["permissions"] != "---p" or row["inode"] != 0
                    or row["name"] != self.GUARD_NAME):
                raise RuntimeError("guard is not private anonymous named PROT_NONE memory")
            coverage.append(row)
            cursor = min(row["end"], end)
            if cursor == end:
                return coverage
        raise RuntimeError("native maps does not cover the entire guard")

    @staticmethod
    def _read_byte(function, pid, address):
        byte = ctypes.c_ubyte(0)
        local = _Iovec(ctypes.cast(ctypes.pointer(byte), ctypes.c_void_p), 1)
        remote = _Iovec(ctypes.c_void_p(address), 1)
        ctypes.set_errno(0)
        result = function(pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
        return {"address": address, "requested_bytes": 1, "return": int(result),
                "errno": ctypes.get_errno(), "value": int(byte.value)}

    def _proof(self, job, record, snapshot, markers):
        if time.monotonic() >= job["deadline"]:
            raise TimeoutError("guard observation deadline elapsed before native reads")
        pid = job["child"].pid
        record["stopped_identity"] = snapshot
        record["markers"] = markers
        data = self._read(f"/proc/{pid}/maps", self.MAX_MAPS)
        maps_path = job["directory"] / "guard-observation.maps"
        with maps_path.open("xb") as stream:
            stream.write(data)
        record["maps"] = {"path": str(maps_path), "sha256": hashlib.sha256(data).hexdigest(),
                          "bytes": len(data)}
        rows = self._maps(data.decode("utf-8"))
        record["guard_coverage"] = self._guard_coverage(
            rows, markers["guard_address"], markers["guard_size"])
        controls = [row for row in rows if row["start"] <= markers["control_address"] < row["end"]]
        if len(controls) != 1 or not controls[0]["permissions"].startswith("rw"):
            raise RuntimeError("case0 native mapping is not readable/writable")
        record["control_mapping"] = controls[0]
        record["native_process_limits"] = self._read(f"/proc/{pid}/limits", 65536).decode()
        record["native_exe_sha256"] = self._sha(f"/proc/{pid}/exe", self.MAX_EXE)
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            raise RuntimeError("observer requires the measured 64-bit Linux host")
        function = ctypes.CDLL(None, use_errno=True).process_vm_readv
        function.argtypes = [ctypes.c_int, ctypes.POINTER(_Iovec), ctypes.c_ulong,
                             ctypes.POINTER(_Iovec), ctypes.c_ulong, ctypes.c_ulong]
        function.restype = ctypes.c_ssize_t
        control = self._read_byte(function, pid, markers["control_address"])
        record["process_vm_readv_control"] = control
        if control["return"] != 1 or control["value"] != 38 or control["errno"] != 0:
            raise RuntimeError("readable case0 control failed; ptrace/access denial is not guard proof")
        guard = self._read_byte(function, pid, markers["guard_address"])
        record["process_vm_readv_guard"] = guard
        if guard["return"] != -1 or guard["errno"] != errno.EFAULT or guard["errno"] != 14:
            raise RuntimeError("mapped guard read did not fail with native EFAULT14")
        record["after_read_identity"] = self._snapshot(pid)
        if not self._matches(job, record["after_read_identity"], stopped=True):
            raise RuntimeError("native identity/stop changed across Linux proof reads")
        if time.monotonic() >= job["deadline"]:
            raise TimeoutError("guard native reads exceeded the observation deadline")

    def _resume(self, job, record):
        # Even errors before the fixture pauses must retain an observer until
        # the bounded deadline, so a subsequently arriving SIGSTOP is resumed.
        while time.monotonic() < job["deadline"]:
            if job["child"].poll() is not None:
                record["resume"] = {"outcome": "process_exited", "signal": None}
                return
            try:
                snapshot = self._snapshot(job["child"].pid)
                if self._matches(job, snapshot, stopped=True):
                    record["before_resume_identity"] = snapshot
                    if job["pidfd"] is None:
                        raise RuntimeError("no owned pidfd; numeric SIGCONT is forbidden")
                    signal.pidfd_send_signal(job["pidfd"], signal.SIGCONT, None, 0)
                    record["resume"] = {"outcome": "sent", "signal": "SIGCONT",
                                        "via": "owned_pidfd", "identity_rechecked": True}
                    return
            except ProcessLookupError:
                record["resume"] = {"outcome": "process_exited", "signal": None}
                return
            time.sleep(min(self.POLL_INTERVAL, max(0.0, job["deadline"] - time.monotonic())))
        # Inspect once at the deadline too; timeout must not strand a process
        # which has already entered the expected stopped native identity.
        snapshot = self._snapshot(job["child"].pid)
        record["before_resume_identity"] = snapshot
        if self._matches(job, snapshot, stopped=True) and job["pidfd"] is not None:
            signal.pidfd_send_signal(job["pidfd"], signal.SIGCONT, None, 0)
            record["resume"] = {"outcome": "sent", "signal": "SIGCONT",
                                "via": "owned_pidfd", "identity_rechecked": True}
            return
        raise RuntimeError("no matching live stopped native identity available for pidfd resume")

    def _observe(self, job):
        record = {"kind": "owned-native-guard-observation", "passed": False,
                  "nonce": job["target"]["nonce"], "pid": job["child"].pid,
                  "initial_starttime_ticks": job.get("starttime"),
                  "expected_exe": {"path": job["target"]["mldr"], **job.get("expected_exe", {})},
                  "argv": job["target"]["argv"], "pidfd_acquired": job["pidfd"] is not None,
                  "popen_arguments_and_environment_unchanged": True,
                  "setup_errors": list(job["setup_errors"]),
                  "source_helper": {"path": str(self._source), "sha256_before": job["source_before"]},
                  "bounds": {"observation_seconds": self.TIMEOUT, "poll_seconds": self.POLL_INTERVAL,
                             "stdout_bytes": self.MAX_STDOUT, "maps_bytes": self.MAX_MAPS,
                             "executable_bytes": self.MAX_EXE, "readv_calls": 2,
                             "readv_bytes_each": 1, "observer_cpu": self.CPU,
                             "join_slack_seconds": self.JOIN_SLACK},
                  "observer_limits": {}, "errors": []}
        try:
            record["observer_thread"] = {"native_tid": threading.get_native_id(),
                                          "affinity_before": sorted(os.sched_getaffinity(0))}
            os.sched_setaffinity(0, {self.CPU})
            record["observer_thread"]["affinity_after"] = sorted(os.sched_getaffinity(0))
            if record["observer_thread"]["affinity_after"] != [self.CPU]:
                raise RuntimeError("observer thread is not pinned to CPU5")
            for name in ("RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_CORE", "RLIMIT_NOFILE", "RLIMIT_NPROC"):
                record["observer_limits"][name] = list(resource.getrlimit(getattr(resource, name)))
            snapshot, markers = self._wait(job)
            record["stdout_snapshot"] = {
                "path": str(job["stdout_path"]), "bytes": len(job["stdout_snapshot"]),
                "sha256": hashlib.sha256(job["stdout_snapshot"]).hexdigest()}
            if job["setup_errors"]:
                raise RuntimeError("observer setup failed; see setup_errors")
            self._proof(job, record, snapshot, markers)
        except Exception as exc:
            record["errors"].append(self._error(exc))
        finally:
            try:
                self._resume(job, record)
            except Exception as exc:
                record["errors"].append(self._error(exc))
            if job["pidfd"] is not None:
                try:
                    os.close(job["pidfd"])
                    record["pidfd_closed"] = True
                except Exception as exc:
                    record["errors"].append(self._error(exc))
                job["pidfd"] = None
            try:
                after = self._sha(self._source, self.MAX_STDOUT)
                record["source_helper"]["sha256_after"] = after
                if after != self._source_sha:
                    raise RuntimeError("observer source changed during the native observation")
            except Exception as exc:
                record["errors"].append(self._error(exc))
            record["elapsed_seconds"] = time.monotonic() - job["started"]
            record["passed"] = (not record["errors"] and not record["setup_errors"]
                                and record.get("resume", {}).get("outcome") == "sent"
                                and "process_vm_readv_guard" in record)
            job["record"] = record
            try:
                if job["proof_path"] is None:
                    raise RuntimeError("no fresh-run proof path was established")
                with job["proof_path"].open("x") as stream:
                    json.dump(record, stream, indent=2)
                    stream.write("\n")
            except Exception as exc:
                job["fatal_error"] = self._error(exc)

    def verified(self, execution):
        nonce = execution.get("nonce")
        with self._lock:
            jobs = list(self._jobs.get(nonce, ()))
        if len(jobs) != 1:
            raise RuntimeError("missing or duplicate actual mldr execution for guard observation")
        job = jobs[0]
        if job["thread"] is None:
            raise RuntimeError(f"observer thread missing: {job.get('fatal_error')}")
        remaining = max(0.0, job["deadline"] - time.monotonic())
        job["thread"].join(remaining + self.JOIN_SLACK)
        if job["thread"].is_alive():
            raise RuntimeError("guard observer did not finish within its bounded join")
        if job.get("fatal_error"):
            raise RuntimeError(f"guard observation could not be saved: {job['fatal_error']}")
        path = job["proof_path"]
        if path is None or not path.is_file():
            raise RuntimeError("guard observation proof is missing")
        proof_data = self._read(path, self.MAX_STDOUT)
        proof = json.loads(proof_data)
        if proof != job.get("record"):
            raise RuntimeError("saved guard observation changed after the observing thread wrote it")
        if proof.get("nonce") != nonce or proof.get("pid") != job["child"].pid:
            raise RuntimeError("guard observation does not match the actual execution")
        if proof.get("passed") is not True or proof.get("errors") or proof.get("setup_errors"):
            raise RuntimeError(f"native guard observation failed: {path}: {proof.get('errors')}")
        if execution.get("exit") != 0:
            raise RuntimeError("native execution failed after guard observation")
        snapshot = job["stdout_snapshot"]
        output = execution.get("stdout", "").encode("utf-8")
        if snapshot is None or not output.startswith(snapshot):
            raise RuntimeError("execution stdout does not contain the observed native prefix")
        if self._markers(output.decode("utf-8"), nonce) != proof["markers"]:
            raise RuntimeError("execution guard/case0 markers changed after observation")
        if hashlib.sha256(snapshot).hexdigest() != proof["stdout_snapshot"]["sha256"]:
            raise RuntimeError("observed stdout prefix hash mismatch")
        maps_path = Path(proof["maps"]["path"])
        if maps_path.parent != job["directory"] or self._sha(maps_path, self.MAX_MAPS) != proof["maps"]["sha256"]:
            raise RuntimeError("saved native maps path/hash mismatch")
        if (proof["source_helper"].get("sha256_before") != self._source_sha
                or proof["source_helper"].get("sha256_after") != self._source_sha
                or self._sha(self._source, self.MAX_STDOUT) != self._source_sha):
            raise RuntimeError("observer helper source hash mismatch")
        return {"passed": True, "nonce": nonce, "pid": proof["pid"],
                "path": str(path), "sha256": hashlib.sha256(proof_data).hexdigest(),
                "maps": proof["maps"], "source_helper": proof["source_helper"],
                "native_exe_sha256": proof["native_exe_sha256"]}
