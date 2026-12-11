Replies a 4.38.33.1 core printed on a lab device on 2026-12-10, kept as they came (the adapter's lab proof and the REV-2528
re-check). labreplies_test.go replays them through the adapter.

- look-onboarding.json: `look --only all --all-labels` on Wikipedia's first screen (a 15-digit ref generation).
- tap-stale.json: `tap @e6~s<older>` on that screen: rc 1, error stale-ref, and the frame the refusal published.
- look-login.json: the same call on Wikipedia's login form: a username field and a secure field (role field, label
  `<secure field>`, no value).
- status-up.json: `status` with Wikipedia running; status-none.json: `status` for a device that is not up.
- app-list.json: `app list`.
