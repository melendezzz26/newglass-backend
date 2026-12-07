"""Persisted shapes for the fixed-lane profiles in the second slot."""

ISOLATED_PROFILE = {"mode": "isolated-worker-v1"}
PROCESS_PROFILE = {"mode": "bounded-process-worker-v1"}
FIXED_LANE_PROFILES = (ISOLATED_PROFILE, PROCESS_PROFILE)
MAX_WORKER_SLOTS = 32
