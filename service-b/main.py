import base64
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import FastAPI, Request, Response
from google.api_core import exceptions as google_exceptions
from google.cloud import firestore

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

RESEARCH_API_URL = os.environ["RESEARCH_API_URL"]
MAX_LOGGED_BODY = 500
PERMANENT_STATUSES = {400, 422}

CLAIMS_COLLECTION = "processed_messages"
FIRESTORE_TIMEOUT = 5.0
# Longest measured pipeline run is about 90s, so a claim older than this
# belongs to a dead worker, not a slow one.
STALE_CLAIM_AFTER = timedelta(minutes=10)

RUN = "run"
DUPLICATE = "duplicate"
IN_FLIGHT = "in_flight"

app = FastAPI()

_claims = None


def get_claims():
    """Return the claims collection, or None if the client cannot be built.

    Built on first use, inside the running event loop, rather than at import.
    A failure here is retried on the next message.
    """
    global _claims
    if _claims is None:
        try:
            _claims = firestore.AsyncClient().collection(CLAIMS_COLLECTION)
        except Exception as e:
            logger.error(
                "DEDUP_ERROR op=client_init (%s), continuing without dedup",
                type(e).__name__
            )
            return None
    return _claims


async def claim_message(message_id, topic, attempt, retry_vanished=True):
    """Claim message_id in Firestore. Returns (decision, owned).

    decision is RUN, DUPLICATE or IN_FLIGHT. owned is True only when this
    request holds the claim and must release it. Any Firestore error fails
    open: (RUN, False), so the dedup store's outage never becomes a service
    outage. The worst case is a duplicate run, which was the status quo.
    """
    claims = get_claims()
    if claims is None:
        return RUN, False

    try:
        doc = claims.document(message_id)
        # create() fails if the document exists, so check and claim are one
        # atomic operation: two instances cannot both win.
        await doc.create(
            {
                "status": "running",
                "claimed_at": firestore.SERVER_TIMESTAMP,
                "topic": topic,
                "attempt": attempt,
            },
            timeout=FIRESTORE_TIMEOUT,
        )
        return RUN, True
    except google_exceptions.AlreadyExists:
        pass
    except Exception as e:
        logger.error(
            "DEDUP_ERROR message_id=%s op=claim (%s), continuing without dedup",
            message_id, type(e).__name__
        )
        return RUN, False

    try:
        snapshot = await doc.get(timeout=FIRESTORE_TIMEOUT)
    except Exception as e:
        logger.error(
            "DEDUP_ERROR message_id=%s op=read_claim (%s), continuing without dedup",
            message_id, type(e).__name__
        )
        return RUN, False

    if not snapshot.exists:
        # The holder released (deleted) the claim between our create and our
        # get, i.e. its run failed. Try to claim once more.
        if retry_vanished:
            return await claim_message(message_id, topic, attempt, retry_vanished=False)
        return RUN, False

    existing = snapshot.to_dict()
    if existing.get("status") == "done":
        logger.info(
            "DUPLICATE message_id=%s attempt=%s already done, acking",
            message_id, attempt
        )
        return DUPLICATE, False

    claimed_at = existing.get("claimed_at")
    # This compares a Firestore server timestamp with the container's clock,
    # so it crosses two clocks. Skew is negligible against a 10 minute margin.
    # claimed_at is timezone-aware UTC, so now() must be too.
    age = datetime.now(timezone.utc) - claimed_at if claimed_at else None
    if age is not None and age < STALE_CLAIM_AFTER:
        logger.warning(
            "IN_FLIGHT message_id=%s attempt=%s claimed %.0fs ago by attempt=%s, retry later",
            message_id, attempt, age.total_seconds(), existing.get("attempt")
        )
        return IN_FLIGHT, False

    # KNOWN LIMITATION: this takeover is not atomic. Two duplicates can both
    # read the same stale claim and both take it over and run. Fixing it needs
    # a Firestore transaction. It requires a crash, then two concurrent
    # duplicates more than ten minutes later, so it is out of scope here.
    logger.warning(
        "STALE_CLAIM message_id=%s attempt=%s claim age=%s by attempt=%s, taking over",
        message_id, attempt,
        f"{age.total_seconds():.0f}s" if age is not None else "unknown",
        existing.get("attempt")
    )
    try:
        await doc.update(
            {"claimed_at": firestore.SERVER_TIMESTAMP, "attempt": attempt},
            timeout=FIRESTORE_TIMEOUT,
        )
    except Exception as e:
        logger.error(
            "DEDUP_ERROR message_id=%s op=takeover (%s), continuing without dedup",
            message_id, type(e).__name__
        )
        return RUN, False
    return RUN, True


async def mark_done(message_id):
    """Mark the claim done. On failure the claim stays running and goes stale
    after 10 minutes, so a later duplicate would rerun the job."""
    try:
        await get_claims().document(message_id).update(
            {"status": "done", "completed_at": firestore.SERVER_TIMESTAMP},
            timeout=FIRESTORE_TIMEOUT,
        )
    except Exception as e:
        logger.error(
            "DEDUP_ERROR message_id=%s op=mark_done (%s)",
            message_id, type(e).__name__
        )


async def release_claim(message_id):
    """Delete the claim after a retryable failure, so Pub/Sub's retry is not
    blocked as IN_FLIGHT by our own bookkeeping."""
    try:
        await get_claims().document(message_id).delete(timeout=FIRESTORE_TIMEOUT)
    except Exception as e:
        logger.error(
            "DEDUP_ERROR message_id=%s op=release (%s), retry may see IN_FLIGHT",
            message_id, type(e).__name__
        )


@app.get("/")
def health():
    return {"status": "ok"}


@app.post("/push")
async def handle_push(request: Request):
    envelope = await request.json()

    message = envelope.get("message", {})
    message_id = message.get("messageId", "unknown")
    attempt = envelope.get("deliveryAttempt", 1)
    raw = message.get("data")

    if not raw:
        logger.warning("message %s has no data field, dropping", message_id)
        return Response(status_code=204)

    try:
        payload = json.loads(base64.b64decode(raw).decode("utf-8"))
    except Exception as e:
        logger.error(
            "message %s could not be decoded (%s), dropping",
            message_id, type(e).__name__
        )
        return Response(status_code=204)

    if not isinstance(payload, dict):
        logger.error(
            "message %s payload is not a JSON object (%s), dropping",
            message_id, type(payload).__name__
        )
        return Response(status_code=204)

    # Without a real messageId every such message would share the "unknown"
    # document and be dropped as a duplicate, so skip dedup for it.
    if "messageId" in message:
        decision, owned = await claim_message(
            message_id, payload.get("topic"), attempt
        )
    else:
        decision, owned = RUN, False
    if decision == DUPLICATE:
        return Response(status_code=204)
    if decision == IN_FLIGHT:
        # 500, not 204: burning one delivery attempt is cheaper than acking
        # work that might then crash. The retry should find status done.
        return Response(status_code=500)

    logger.info(
        "START message_id=%s attempt=%s topic=%r",
        message_id, attempt, payload.get("topic")
    )

    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=240.0) as client:
            response = await client.post(f"{RESEARCH_API_URL}/research", json=payload)
            response.raise_for_status()
            result = response.json()
    except httpx.HTTPStatusError as e:
        elapsed = time.monotonic() - start
        status = e.response.status_code
        if status in PERMANENT_STATUSES:
            body = e.response.text
            if len(body) > MAX_LOGGED_BODY:
                body = body[:MAX_LOGGED_BODY] + "...[truncated]"
            logger.error(
                "REJECTED message_id=%s attempt=%s after %.1fs status=%s body=%r, dropping",
                message_id, attempt, elapsed, status, body
            )
            if owned:
                await mark_done(message_id)
            return Response(status_code=204)
        logger.error(
            "FAILED message_id=%s attempt=%s after %.1fs (HTTPStatusError status=%s)",
            message_id, attempt, elapsed, status
        )
        if owned:
            await release_claim(message_id)
        return Response(status_code=500)
    except Exception as e:
        elapsed = time.monotonic() - start
        logger.error(
            "FAILED message_id=%s attempt=%s after %.1fs (%s)",
            message_id, attempt, elapsed, type(e).__name__
        )
        if owned:
            await release_claim(message_id)
        return Response(status_code=500)

    elapsed = time.monotonic() - start
    logger.info(
        "DONE message_id=%s attempt=%s in %.1fs report_chars=%s sources=%s",
        message_id, attempt, elapsed,
        len(result.get("report", "")), len(result.get("urls", []))
    )
    if owned:
        await mark_done(message_id)

    return Response(status_code=204)
