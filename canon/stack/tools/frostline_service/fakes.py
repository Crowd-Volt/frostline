"""Scripted ports for exercising policy without a device or host process."""

from collections import deque
from collections.abc import Iterable
from threading import Lock

from frostline_domain import request
from frostline_domain.budget import exhausted
from frostline_domain.model import (
    ActionReceipt,
    Budget,
    CommandError,
    InputPlan,
    MonotonicNS,
    Observation,
    SessionKey,
    SessionPhase,
    Snapshot,
)
from frostline_domain.request import State as OperationState

from frostline_service.ports import (
    Artifact,
    ArtifactHandle,
    Clock,
    Device,
    EvidenceRequest,
    OperationKey,
    ProcessHandle,
)

ZERO = MonotonicNS(0)


class ManualClock:
    def __init__(self, now: MonotonicNS = ZERO) -> None:
        self._now = now

    def now(self) -> MonotonicNS:
        return self._now

    def wait_until(self, at: MonotonicNS) -> None:
        self._now = max(self._now, at)


class ScriptedDevice:
    def __init__(
        self,
        clock: Clock,
        observations: Iterable[Observation | CommandError] = (),
        receipts: Iterable[ActionReceipt | CommandError] = (),
    ) -> None:
        self._clock = clock
        self._observations = deque(observations)
        self._receipts = deque(receipts)
        self._injected: set[tuple[SessionKey, str]] = set()
        self.observations: list[tuple[EvidenceRequest, Budget]] = []
        self.injections: list[tuple[InputPlan, str, Budget]] = []

    def observe(
        self, request: EvidenceRequest, budget: Budget
    ) -> Observation | CommandError:
        if self._clock.now() > budget.deadline:
            return CommandError(
                "deadline", "settle", "none", "observation budget expired"
            )
        self.observations.append((request, budget))
        if not self._observations:
            return CommandError(
                "evidence-unavailable", "settle", "none", "no scripted observation"
            )
        return self._observations.popleft()

    def inject(
        self, plan: InputPlan, request_id: str, budget: Budget
    ) -> ActionReceipt | CommandError:
        if exhausted(budget, self._clock.now()):
            return CommandError(
                "deadline", "inject", "none", "injection budget expired"
            )
        key = (plan.session_key, request_id)
        if key in self._injected:
            raise AssertionError("duplicate injection")
        self._injected.add(key)
        self.injections.append((plan, request_id, budget))
        if not self._receipts:
            return CommandError(
                "outcome-unknown", "inject", "unknown", "no scripted receipt"
            )
        return self._receipts.popleft()


class InMemoryStateStore:
    def __init__(self) -> None:
        self._snapshots: dict[str, Snapshot] = {}
        self._operations: dict[OperationKey, OperationState] = {}
        self._lock = Lock()

    def load(self, device_id: str) -> Snapshot | None:
        with self._lock:
            return self._snapshots.get(device_id)

    def compare_and_swap(
        self, expected: Snapshot | None, replacement: Snapshot
    ) -> bool:
        device_id = replacement.session_key.device_id
        if expected is not None:
            if (
                expected.session_key.device_id != device_id
                or replacement.revision <= expected.revision
            ):
                return False
            generation = replacement.session_key.generation
            prior = expected.session_key.generation
            terminal = expected.phase in (SessionPhase.ENDED, SessionPhase.CLEANED)
            if generation == prior:
                if (
                    terminal
                    or replacement.app_epoch < expected.app_epoch
                    or replacement.owner != expected.owner
                ):
                    return False
            elif (
                generation != prior + 1
                or not terminal
                or replacement.phase is not SessionPhase.CLAIMED
                or replacement.app_epoch != 0
            ):
                return False
        with self._lock:
            if self._snapshots.get(device_id) != expected:
                return False
            self._snapshots[device_id] = replacement
            return True

    def operation(self, key: OperationKey) -> OperationState | None:
        with self._lock:
            return self._operations.get(key)

    def compare_and_swap_operation(
        self, expected: OperationState | None, replacement: OperationState
    ) -> bool:
        operation = replacement.operation
        key = OperationKey(
            operation.owner, operation.plan.session_key, operation.request_id
        )
        if expected is None:
            if not isinstance(replacement, request.IntentRecorded):
                return False
        else:
            if expected.operation != operation:
                return False
            previous = request.phase_of(expected)
            target = request.phase_of(replacement)
            if not any(
                source is previous and destination is target
                for source, _, destination in request.TRANSITIONS
            ):
                return False
        with self._lock:
            if self._operations.get(key) != expected:
                return False
            self._operations[key] = replacement
            return True


class RecordingArtifacts:
    def __init__(self) -> None:
        self.published: list[tuple[SessionKey, Artifact]] = []

    def publish(self, session: SessionKey, artifact: Artifact) -> ArtifactHandle:
        self.published.append((session, artifact))
        return artifact.handle


class RecordingProcessHost:
    def __init__(self, exits: Iterable[int | None] = ()) -> None:
        self.started: list[tuple[SessionKey, tuple[str, ...]]] = []
        self.stopped: list[tuple[SessionKey, ProcessHandle]] = []
        self.waited: list[tuple[SessionKey, ProcessHandle, Budget]] = []
        self._exits = deque(exits)

    def start(self, session: SessionKey, argv: tuple[str, ...]) -> ProcessHandle:
        self.started.append((session, argv))
        return ProcessHandle(str(len(self.started)))

    def stop(self, session: SessionKey, process: ProcessHandle) -> None:
        self.stopped.append((session, process))

    def wait(
        self, session: SessionKey, process: ProcessHandle, budget: Budget
    ) -> int | None:
        self.waited.append((session, process, budget))
        return self._exits.popleft() if self._exits else None


class RecordingHandoff:
    def __init__(self, result: Device | CommandError) -> None:
        self.result = result
        self.opened: list[tuple[str, str]] = []

    def open(self, owner: str, device_id: str) -> Device | CommandError:
        self.opened.append((owner, device_id))
        return self.result
