"""Defaults shared by CLI declarations and command implementations."""

EXPECT_TIMEOUT_S = 10.0
LOOP_SHARE = 0.12  # a looping region may cover at most this share of the tiles
WAIT_STILL_S = 0.0  # dj-field B13 (#1313): a still screen is not a failure (a splash, a model turn): the timeout is honoured
KICK_PT, KICK_MS = 16.0, 100.0
SCROLL_MAX_PAGES = 100

DEFAULT_LABEL_LIMIT = 50
TEAM_CACHE_WARM_TIMEOUT_S = 2400
