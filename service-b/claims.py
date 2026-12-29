"""Pure decision logic for an existing Firestore claim. No I/O, no logging.

Kept out of main.py because importing main reads RESEARCH_API_URL from the
environment and imports the Firestore client, so the tests would need both.
"""
from datetime import timedelta

# Longest measured run is 183.2s including a cold start (29 Dec 2026), and the
# caller's httpx timeout is 240s, so a claim older than this belongs to a dead
# worker, not a slow one.
STALE_CLAIM_AFTER = timedelta(minutes=10)

DUPLICATE = "duplicate"
IN_FLIGHT = "in_flight"
STALE = "stale"


def decide_existing_claim(existing, now):
    """Decide what to do about a claim document that already exists.

    existing is the document as a dict. now must be timezone-aware, because
    claimed_at from Firestore is timezone-aware UTC and subtracting the two
    kinds raises TypeError.

    Returns (decision, age). decision is DUPLICATE, IN_FLIGHT or STALE. age is
    a timedelta, or None when claimed_at is missing.

    - status "done": DUPLICATE, whatever claimed_at says.
    - any other status, including a missing or unknown one: decided by age.
      Under STALE_CLAIM_AFTER is IN_FLIGHT; exactly at it or older is STALE.
    - claimed_at missing: STALE. A claim with no time can never age out, so
      treating it as in flight would block the message until dead letter.
    - claimed_at in the future (clock skew): negative age, so IN_FLIGHT.
    """
    if existing.get("status") == "done":
        return DUPLICATE, None

    claimed_at = existing.get("claimed_at")
    # This compares a Firestore server timestamp with the container's clock,
    # so it crosses two clocks. Skew is negligible against a 10 minute margin.
    age = now - claimed_at if claimed_at else None
    if age is not None and age < STALE_CLAIM_AFTER:
        return IN_FLIGHT, age
    return STALE, age


def takeover_fields(attempt, claimed_at):
    """Fields written when taking over a stale claim.

    status is reset to "running" so a takeover never leaves an unexpected
    status in place. claimed_at is passed in (firestore.SERVER_TIMESTAMP in
    main.py) so this module does not import the Firestore client.
    """
    return {"status": "running", "claimed_at": claimed_at, "attempt": attempt}
