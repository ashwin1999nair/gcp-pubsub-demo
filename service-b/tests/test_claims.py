from datetime import datetime, timedelta, timezone

import pytest

from claims import (
    DUPLICATE,
    IN_FLIGHT,
    STALE,
    STALE_CLAIM_AFTER,
    decide_existing_claim,
    takeover_fields,
)

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


def running(claimed_at):
    return {"status": "running", "claimed_at": claimed_at, "attempt": 1}


def test_done_is_duplicate():
    existing = {"status": "done", "claimed_at": NOW - timedelta(seconds=30)}
    assert decide_existing_claim(existing, NOW) == (DUPLICATE, None)


def test_done_is_duplicate_even_when_old():
    existing = {"status": "done", "claimed_at": NOW - timedelta(days=3)}
    assert decide_existing_claim(existing, NOW)[0] == DUPLICATE


def test_running_30s_ago_is_in_flight():
    decision, age = decide_existing_claim(running(NOW - timedelta(seconds=30)), NOW)
    assert decision == IN_FLIGHT
    assert age == timedelta(seconds=30)


def test_running_11_minutes_ago_is_stale():
    decision, age = decide_existing_claim(running(NOW - timedelta(minutes=11)), NOW)
    assert decision == STALE
    assert age == timedelta(minutes=11)


def test_exactly_at_boundary_is_stale():
    # The check is age < STALE_CLAIM_AFTER, so exactly 10:00 is stale.
    decision, _ = decide_existing_claim(running(NOW - STALE_CLAIM_AFTER), NOW)
    assert decision == STALE


def test_one_microsecond_under_boundary_is_in_flight():
    claimed_at = NOW - STALE_CLAIM_AFTER + timedelta(microseconds=1)
    assert decide_existing_claim(running(claimed_at), NOW)[0] == IN_FLIGHT


def test_claimed_at_none_is_stale():
    assert decide_existing_claim(running(None), NOW) == (STALE, None)


def test_claimed_at_missing_is_stale():
    assert decide_existing_claim({"status": "running"}, NOW) == (STALE, None)


def test_claimed_at_in_future_is_in_flight():
    # Clock skew: the 21 Dec live check computed an age of -21s.
    decision, age = decide_existing_claim(running(NOW + timedelta(seconds=21)), NOW)
    assert decision == IN_FLIGHT
    assert age == timedelta(seconds=-21)


def test_unexpected_status_recent_is_in_flight():
    existing = {"status": "failed", "claimed_at": NOW - timedelta(seconds=30)}
    assert decide_existing_claim(existing, NOW)[0] == IN_FLIGHT


def test_unexpected_status_old_is_stale():
    existing = {"status": "failed", "claimed_at": NOW - timedelta(minutes=11)}
    assert decide_existing_claim(existing, NOW)[0] == STALE


def test_empty_document_is_stale():
    assert decide_existing_claim({}, NOW) == (STALE, None)


def test_naive_now_raises_type_error():
    # Firestore returns claimed_at timezone-aware; a naive now() cannot be
    # subtracted from it (verified live on 21 Dec).
    naive_now = datetime(2026, 12, 24, 12, 0, 0)
    with pytest.raises(TypeError):
        decide_existing_claim(running(NOW - timedelta(seconds=30)), naive_now)


def test_unparseable_claimed_at_raises():
    # The pure function does not guard against a bad type; main.py catches
    # this and fails open with DEDUP_ERROR op=decide.
    with pytest.raises(TypeError):
        decide_existing_claim(running("2026-12-24T11:59:30Z"), NOW)


def test_takeover_resets_status_to_running():
    sentinel = object()
    assert takeover_fields(3, sentinel) == {
        "status": "running",
        "claimed_at": sentinel,
        "attempt": 3,
    }
