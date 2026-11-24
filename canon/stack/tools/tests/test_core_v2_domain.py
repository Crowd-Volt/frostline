"""Check coordinate planning, budget and settle against typed replay evidence."""

import unittest
from dataclasses import replace
from random import Random

from frostline_domain import lifecycle, settle
from frostline_domain.budget import bound, exhausted
from frostline_domain.machine import IllegalTransition
from frostline_domain.model import (
    AX,
    Activity,
    AppMilliseconds,
    Budget,
    CommandError,
    CompositeExpectation,
    DeliveredReceipt,
    DeviceMode,
    Evidence,
    Expectation,
    Expected,
    Geometry,
    HostDurationNS,
    InputPlan,
    InvalidValue,
    LayerHash,
    LayerHashUnavailable,
    Missing,
    ModelOnly,
    MonotonicNS,
    Observation,
    Orientation,
    PixelDiff,
    Point,
    Presented,
    QueuedReceipt,
    Rect,
    Route,
    SampleIdentity,
    SessionKey,
    SessionPhase,
    Snapshot,
    Space,
    Stale,
    TapArgs,
    TileDamage,
    WaitMode,
)
from frostline_domain.tap import plan_tap

SESSION = SessionKey("d1", 3)
SNAPSHOT = Snapshot(1, SESSION, "owner", SessionPhase.READY, 2, 8)
RECEIPT = DeliveredReceipt(SESSION, 2, "request", MonotonicNS(100))
BUDGET = Budget(MonotonicNS(200))
ARGS = TapArgs(Point(200, 100, Space.INTERFACE), AppMilliseconds(80))
GEOMETRY = Geometry(402, 874, Orientation.LANDSCAPE_RIGHT)
WINDOWS = settle.Windows(HostDurationNS(12), HostDurationNS(24), HostDurationNS(36))
STATE = settle.Sampling(RECEIPT, BUDGET, WINDOWS, GEOMETRY)
PLAN = InputPlan(
    SESSION,
    2,
    Point(302, 200, Space.DISPLAY),
    ARGS.hold,
    Route.CONTROL,
    WaitMode.SETTLE,
    Expectation.NONE,
)
DAMAGE = Rect(1, 2, 3, 4, Space.DISPLAY)


def observed(
    at: int,
    evidence: tuple[Evidence, ...] = (PixelDiff(None),),
    *,
    presented_at: int | None = None,
) -> Presented:
    stamp = SampleIdentity(SESSION, 2, at, MonotonicNS(at))
    return Presented(
        stamp, MonotonicNS(at if presented_at is None else presented_at), evidence
    )


def feed(
    state: settle.State, observation: Presented
) -> tuple[settle.State, settle.Decision]:
    return settle.transition(state, settle.Sample(observation.sample.at, observation))


class TapTest(unittest.TestCase):
    def test_interface_transforms(self) -> None:
        points = {
            Orientation.PORTRAIT: (200, 100),
            Orientation.UPSIDE_DOWN: (202, 774),
            Orientation.LANDSCAPE_RIGHT: (302, 200),
            Orientation.LANDSCAPE_LEFT: (100, 674),
        }
        for orientation, point in points.items():
            with self.subTest(orientation=orientation):
                geometry = replace(GEOMETRY, orientation=orientation)
                result = plan_tap(ARGS, SNAPSHOT, geometry)
                self.assertEqual(
                    result, replace(PLAN, point=Point(*point, Space.DISPLAY))
                )
        display = replace(ARGS, point=Point(200, 100, Space.DISPLAY))
        self.assertEqual(
            plan_tap(display, SNAPSHOT, GEOMETRY), replace(PLAN, point=display.point)
        )

    def test_routes_wait_and_dead_generations(self) -> None:
        for mode in DeviceMode:
            result = plan_tap(ARGS, SNAPSHOT, GEOMETRY, mode)
            assert isinstance(result, InputPlan)
            self.assertIs(
                result.route,
                Route.CONTROL if mode is DeviceMode.CONTROL else Route.MAILBOX,
            )
            self.assertIs(
                result.wait,
                WaitMode.IMMEDIATE
                if mode is DeviceMode.FRAME_STEP
                else WaitMode.SETTLE,
            )
        long_press = replace(
            ARGS, hold=AppMilliseconds(10_001), wait=WaitMode.IMMEDIATE
        )
        self.assertEqual(
            plan_tap(long_press, SNAPSHOT, GEOMETRY),
            replace(
                PLAN, hold=long_press.hold, route=Route.MAILBOX, wait=WaitMode.IMMEDIATE
            ),
        )
        invalid = plan_tap(
            replace(ARGS, expectation=Expectation.VISIBLE),
            SNAPSHOT,
            GEOMETRY,
            DeviceMode.FRAME_STEP,
        )
        self.assertEqual(
            invalid,
            CommandError("usage", "plan", "none", "expectation requires a live clock"),
        )
        for slot in (
            lifecycle.Vacant(SESSION.device_id),
            *(
                replace(SNAPSHOT, phase=phase)
                for phase in (
                    SessionPhase.ENDED,
                    SessionPhase.FAILED,
                    SessionPhase.CLEANED,
                    SessionPhase.STOPPING,
                    SessionPhase.CLEANING,
                )
            ),
        ):
            result = plan_tap(ARGS, slot, GEOMETRY)
            assert isinstance(result, CommandError)
            self.assertEqual(result.code, "stale-session")

    def test_decode_rejects_invalid_values(self) -> None:
        for x in (float("nan"), float("inf"), -float("inf"), 10**500):
            with self.assertRaises(InvalidValue):
                Point(x, 0, Space.DISPLAY)
        for hold in (-1, 2**32):
            with self.assertRaises(InvalidValue):
                replace(ARGS, hold=AppMilliseconds(hold))
        with self.assertRaises(InvalidValue):
            replace(GEOMETRY, width=0)
        with self.assertRaises(InvalidValue):
            replace(SNAPSHOT, time_scale=1001)
        with self.assertRaises(InvalidValue):
            replace(SESSION, generation=-1)
        with self.assertRaises(InvalidValue):
            replace(SNAPSHOT, revision=-1)
        with self.assertRaises(InvalidValue):
            replace(SNAPSHOT, app_epoch=-1)
        with self.assertRaises(InvalidValue):
            replace(WINDOWS, interval=HostDurationNS(0))
        with self.assertRaises(InvalidValue):
            observed(110, ())
        with self.assertRaises(InvalidValue):
            observed(110, presented_at=111)
        with self.assertRaises(InvalidValue):
            Budget(MonotonicNS(-1))
        outside = replace(ARGS, point=Point(874, 100, Space.INTERFACE))
        self.assertIsInstance(plan_tap(outside, SNAPSHOT, GEOMETRY), CommandError)

    def test_budget_never_extends_through_nested_requests(self) -> None:
        rng = Random(830)
        for _ in range(128):
            now = rng.randrange(10**12)
            budget = Budget(MonotonicNS(now + rng.randrange(10**11)))
            for _ in range(32):
                now += rng.randrange(10**9)
                scale = rng.randint(1, 1000)
                snapshot = replace(SNAPSHOT, time_scale=scale)
                duration = AppMilliseconds(rng.randrange(1000))
                reduced = bound(budget, MonotonicNS(now), duration, snapshot)
                self.assertEqual(
                    reduced.deadline,
                    min(budget.deadline, now + duration * scale * 1_000_000),
                )
                self.assertEqual(
                    exhausted(reduced, MonotonicNS(now)), now >= reduced.deadline
                )
                budget = reduced
        self.assertEqual(
            settle.Windows.from_app(
                SNAPSHOT,
                AppMilliseconds(50),
                AppMilliseconds(100),
                AppMilliseconds(200),
            ).quiet,
            800_000_000,
        )


class SettleTest(unittest.TestCase):
    def test_probe_at_deadline_can_complete_quiet_window(self) -> None:
        first = observed(176)
        state, _ = feed(STATE, first)
        state, decision = feed(state, observed(188))
        self.assertEqual(decision, settle.ObserveAt(BUDGET.deadline))
        final = observed(200)
        self.assertEqual(
            feed(state, final), (settle.Settled(final), settle.Settled(final))
        )

    def test_single_post_action_sample_cannot_settle(self) -> None:
        final = observed(200)
        self.assertEqual(
            feed(STATE, final),
            (settle.EvidenceUnavailable(), settle.EvidenceUnavailable()),
        )

    def test_pre_action_sample_is_used_only_as_change_baseline(self) -> None:
        baseline = observed(97, (LayerHash("before", True),))
        state, _ = settle.transition(STATE, settle.Sample(RECEIPT.at, baseline))
        assert isinstance(state, settle.Sampling)
        self.assertEqual(state.baseline, baseline)
        state, _ = feed(state, observed(101, (LayerHash("after", True),)))
        assert isinstance(state, settle.Sampling)
        self.assertIs(state.motion, settle.Motion.MOVING)
        state, _ = feed(state, observed(103, (LayerHash("after", True),)))
        fresh = observed(127, (LayerHash("after", True),))
        self.assertEqual(feed(state, fresh)[1], settle.Settled(fresh))

    def test_unchanged_wait_is_measured_from_receipt(self) -> None:
        state, _ = feed(STATE, observed(101))
        state, decision = feed(state, observed(125))
        self.assertIsInstance(decision, settle.ObserveAt)
        last = observed(136)
        self.assertEqual(feed(state, last)[1], settle.Settled(last))

    def test_unpinned_layers_fall_back_and_pending_animation_blocks(self) -> None:
        priors = (LayerHashUnavailable(), PixelDiff(None))
        state, _ = feed(STATE, observed(161, priors))
        moving = observed(
            200,
            (
                LayerHash("hash", False),
                PixelDiff(None),
                Activity(7, DAMAGE, True, "request"),
            ),
        )
        self.assertEqual(feed(state, moving)[1], settle.MovingAtDeadline(moving))
        fallback = observed(200, priors)
        self.assertEqual(feed(state, fallback)[1], settle.Settled(fallback))

    def test_activity_counter_and_damage_distinguish_movement(self) -> None:
        state, _ = feed(STATE, observed(160, (Activity(10, None, False, "frame"),)))
        movement = observed(200, (Activity(11, DAMAGE, False, "frame"),))
        self.assertEqual(feed(state, movement)[1], settle.MovingAtDeadline(movement))
        restart = observed(200, (Activity(2, DAMAGE, False, "frame"),))
        self.assertEqual(feed(state, restart)[1], settle.EvidenceUnavailable())

    def test_expectations_require_their_own_evidence_and_visual_quiet(self) -> None:
        # x=700 is onscreen in landscape interface space, but not on the display.
        frame = Rect(700, 25, 30, 30, Space.INTERFACE)
        visible = AX(True, True, frame, 2, "before")
        gone = AX(False, False, None, 2, "before")
        both = replace(visible, gone_target_present=False)
        offscreen = replace(visible, frame=replace(frame, space=Space.DISPLAY))
        navigated = replace(visible, screen_id="after")
        visible_change = CompositeExpectation(
            frozenset({Expectation.VISIBLE, Expectation.CHANGE})
        )
        visible_gone = CompositeExpectation(
            frozenset({Expectation.VISIBLE, Expectation.GONE})
        )
        expectations: tuple[Expected, ...] = (
            *Expectation,
            visible_change,
            visible_gone,
        )
        still = PixelDiff(None)
        cases: tuple[
            tuple[str, tuple[Evidence, ...], bool, tuple[Expected, ...]], ...
        ] = (
            ("visual only", (still,), False, (Expectation.NONE,)),
            ("AX only", (visible,), False, ()),
            (
                "visible",
                (still, visible),
                False,
                (Expectation.NONE, Expectation.VISIBLE),
            ),
            ("absent", (still, gone), False, (Expectation.NONE, Expectation.GONE)),
            ("offscreen", (still, offscreen), False, (Expectation.NONE,)),
            (
                "unhittable",
                (still, replace(visible, hit=False)),
                False,
                (Expectation.NONE,),
            ),
            ("moving", (PixelDiff(DAMAGE), visible), True, ()),
            ("changed", (still,), True, (Expectation.NONE, Expectation.CHANGE)),
            (
                "visible and changed",
                (still, visible),
                True,
                (
                    Expectation.NONE,
                    Expectation.VISIBLE,
                    Expectation.CHANGE,
                    visible_change,
                ),
            ),
            (
                "visible and gone",
                (still, both),
                False,
                (Expectation.NONE, Expectation.VISIBLE, Expectation.GONE, visible_gone),
            ),
            (
                "navigated",
                (still, navigated),
                False,
                (Expectation.NONE, Expectation.VISIBLE, Expectation.NAVIGATED),
            ),
        )
        baseline = observed(97, (visible,))
        for name, evidence, changed, expected in cases:
            for expectation in expectations:
                with self.subTest(evidence=name, expectation=expectation):
                    initial = replace(STATE, expectation=expectation)
                    state, _ = settle.transition(
                        initial, settle.Sample(RECEIPT.at, baseline)
                    )
                    if changed:
                        state, _ = feed(state, observed(120, (PixelDiff(DAMAGE),)))
                    state, decision = feed(state, observed(160, evidence))
                    if isinstance(state, settle.Sampling):
                        _, decision = feed(state, observed(200, evidence))
                    self.assertEqual(
                        isinstance(decision, settle.Settled), expectation in expected
                    )

    def test_static_screen_can_settle_on_fresh_ax_plus_activity_without_render(
        self,
    ) -> None:
        ax = AX(True, True, DAMAGE, 2)
        activity = Activity(7, None, False, None)
        initial = replace(STATE, expectation=Expectation.VISIBLE)
        for channels in ((ax, activity), (ax,), (activity,), (ax, PixelDiff(None))):
            with self.subTest(channels=channels):
                state, _ = feed(initial, observed(140, channels, presented_at=90))
                state, _ = feed(state, observed(160, channels, presented_at=90))
                final = observed(200, channels, presented_at=90)
                _, result = feed(state, final)
                self.assertEqual(
                    result,
                    settle.Settled(final)
                    if channels == (ax, activity)
                    else settle.EvidenceUnavailable(),
                )

    def test_invalid_sampling_internals_are_rejected(self) -> None:
        with self.assertRaises(InvalidValue):
            replace(STATE, motion=settle.Motion.MOVING)
        with self.assertRaises(InvalidValue):
            replace(STATE, quiet_since=MonotonicNS(-1))
        with self.assertRaises(InvalidValue):
            replace(STATE, previous=observed(140))
        state, _ = feed(STATE, observed(160))
        assert isinstance(state, settle.Sampling)
        with self.assertRaises(InvalidValue):
            replace(state, quiet_since=MonotonicNS(170))

    def test_first_still_sample_corroborates_quiet_at_last_moving_capture(self) -> None:
        moved = observed(160, (PixelDiff(DAMAGE),))
        state, _ = feed(STATE, moved)
        for at, settled in ((183, False), (184, True), (185, True)):
            with self.subTest(at=at):
                _, result = feed(state, observed(at))
                self.assertEqual(isinstance(result, settle.Settled), settled)

    def test_torn_final_sample_preserves_recent_motion(self) -> None:
        for move_at, recent in ((175, False), (176, True), (199, True)):
            with self.subTest(move_at=move_at):
                moving = observed(move_at, (PixelDiff(DAMAGE),))
                state, _ = feed(STATE, moving)
                torn = Missing(observed(200).sample)
                _, result = settle.transition(
                    state, settle.Sample(BUDGET.deadline, torn)
                )
                self.assertEqual(
                    result,
                    settle.MovingAtDeadline(moving)
                    if recent
                    else settle.EvidenceUnavailable(),
                )

    def test_small_persistent_loops_settle_while_migrating_motion_does_not(
        self,
    ) -> None:
        rng = Random(840)
        policy = settle.LoopPolicy(0.12, HostDurationNS(48))
        for _ in range(96):
            size = rng.randint(2, 28)
            first = Rect(0, 0, size, size, Space.DISPLAY)
            near = replace(first, x=rng.randrange(12), y=rng.randrange(10))
            far = replace(first, x=GEOMETRY.width - size, y=GEOMETRY.height - size)
            for other, should_settle in ((near, True), (far, False)):
                state: settle.State = replace(STATE, loop=policy)
                for sequence, at in enumerate((112, 124, 136, 148, 160, 172, 184, 200)):
                    moved = observed(
                        at, (PixelDiff(first if sequence % 2 == 0 else other),)
                    )
                    state, _ = feed(state, moved)
                    if not isinstance(state, settle.Sampling):
                        break
                self.assertEqual(isinstance(state, settle.Settled), should_settle)
                if isinstance(state, settle.Settled):
                    self.assertIsNotNone(state.localized_motion)
                else:
                    self.assertIsInstance(state, settle.MovingAtDeadline)

    def test_caret_blinks_survive_torn_reads_and_outside_motion_resets_hold(
        self,
    ) -> None:
        ms = 1_000_000
        windows = settle.Windows(
            HostDurationNS(50 * ms), HostDurationNS(250 * ms), HostDurationNS(700 * ms)
        )
        state = replace(
            STATE,
            windows=windows,
            budget=Budget(MonotonicNS(2500 * ms)),
            loop=settle.LoopPolicy(0.12, HostDurationNS(1000 * ms)),
        )
        full = Rect(0, 0, GEOMETRY.width, GEOMETRY.height, Space.DISPLAY)
        rng = Random(851)
        for _ in range(64):
            start = rng.randrange(100, 125)
            initial, _ = feed(state, observed(start * ms, (PixelDiff(DAMAGE),)))
            torn = Missing(observed((start + 250) * ms).sample)
            initial, _ = settle.transition(initial, settle.Sample(torn.sample.at, torn))
            moving = observed((start + 500) * ms, (PixelDiff(DAMAGE),))
            earlier, _ = feed(initial, moving)
            torn = Missing(observed((start + 750) * ms).sample)
            earlier, _ = settle.transition(earlier, settle.Sample(torn.sample.at, torn))
            at_hold = observed((start + 1000) * ms, (PixelDiff(DAMAGE),))
            self.assertEqual(feed(earlier, at_hold)[1], settle.Settled(at_hold, DAMAGE))

            outside, _ = feed(initial, observed((start + 450) * ms, (PixelDiff(full),)))
            inside, _ = feed(outside, moving)
            self.assertIsInstance(feed(inside, at_hold)[1], settle.ObserveAt)

        inside, _ = feed(state, observed(100 * ms, (PixelDiff(DAMAGE),)))
        inside, _ = feed(inside, observed(950 * ms, (PixelDiff(DAMAGE),)))
        still = observed(1100 * ms)
        self.assertEqual(feed(inside, still)[1], settle.Settled(still, DAMAGE))

    def test_async_capture_clamps_localized_anchor_to_observation(self) -> None:
        initial = replace(STATE, loop=settle.LoopPolicy(0.12, HostDurationNS(24)))
        state, _ = settle.transition(initial, settle.Sample(MonotonicNS(150)))
        captured = observed(140, (PixelDiff(DAMAGE),))
        state, _ = settle.transition(state, settle.Sample(MonotonicNS(155), captured))
        assert isinstance(state, settle.Sampling)
        self.assertEqual(
            state.localized,
            settle.LocalizedMotion(DAMAGE, captured.sample.at, captured.sample.at),
        )

    def test_sparse_tiles_keep_localized_motion_even_with_wide_bounds(self) -> None:
        policy = settle.LoopPolicy(0.12, HostDurationNS(24))
        region = Rect(0, 0, 402, 874, Space.DISPLAY)
        state: settle.State = replace(STATE, loop=policy)
        for at in (112, 124, 136):
            sparse = TileDamage(frozenset({0, 71}), 72)
            sample = observed(at, (PixelDiff(region, sparse),))
            state, _ = feed(state, sample)
        self.assertEqual(state, settle.Settled(sample, region))

    def test_adversarial_sample_sequences_never_prove_settlement(self) -> None:
        rng = Random(832)
        for _ in range(128):
            state: settle.State = STATE
            now = RECEIPT.at
            for _ in range(12):
                now = MonotonicNS(now + rng.randint(1, 7))
                previous = observed(now)
                observation: Observation = rng.choice(
                    (
                        Missing(previous.sample),
                        Stale(previous.sample),
                        ModelOnly(previous.sample, AX(True, True, DAMAGE, 3)),
                        replace(
                            previous,
                            presented_at=MonotonicNS(rng.randrange(RECEIPT.at + 1)),
                        ),
                        replace(previous, sample=replace(previous.sample, app_epoch=3)),
                        replace(
                            previous,
                            sample=replace(
                                previous.sample, session_key=SessionKey("d2", 3)
                            ),
                        ),
                        replace(
                            previous,
                            sample=replace(
                                previous.sample,
                                session_key=replace(
                                    SESSION, generation=rng.choice((2, 4))
                                ),
                            ),
                        ),
                        observed(now + 1),
                    )
                )
                state, decision = settle.transition(
                    state, settle.Sample(now, observation)
                )
                assert isinstance(decision, settle.ObserveAt)
                self.assertGreater(decision.at, now)
                self.assertLessEqual(decision.at, BUDGET.deadline)
            state, result = settle.transition(state, settle.Sample(BUDGET.deadline))
            self.assertEqual(result, settle.EvidenceUnavailable())
            with self.assertRaises(IllegalTransition):
                feed(state, observed(201))

    def test_backward_host_time_is_refused(self) -> None:
        state, _ = feed(STATE, observed(170))
        with self.assertRaises(IllegalTransition):
            feed(state, observed(169))

    def test_quiet_frame_never_reroutes_queued_input(self) -> None:
        queued = QueuedReceipt(SESSION, 2, "queued", RECEIPT.at)
        state, decision = feed(replace(STATE, receipt=queued), observed(170))
        self.assertEqual(
            (state, decision),
            (settle.NotDelivered(queued), settle.NotDelivered(queued)),
        )
        with self.assertRaises(IllegalTransition):
            feed(state, observed(200))
