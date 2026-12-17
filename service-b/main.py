import base64
import json
import logging
import os
import time

import httpx
from fastapi import FastAPI, Request, Response

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

RESEARCH_API_URL = os.environ["RESEARCH_API_URL"]
MAX_LOGGED_BODY = 500
PERMANENT_STATUSES = {400, 422}

app = FastAPI()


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
            return Response(status_code=204)
        logger.error(
            "FAILED message_id=%s attempt=%s after %.1fs (HTTPStatusError status=%s)",
            message_id, attempt, elapsed, status
        )
        return Response(status_code=500)
    except Exception as e:
        elapsed = time.monotonic() - start
        logger.error(
            "FAILED message_id=%s attempt=%s after %.1fs (%s)",
            message_id, attempt, elapsed, type(e).__name__
        )
        return Response(status_code=500)

    elapsed = time.monotonic() - start
    logger.info(
        "DONE message_id=%s attempt=%s in %.1fs report_chars=%s sources=%s",
        message_id, attempt, elapsed,
        len(result.get("report", "")), len(result.get("urls", []))
    )

    return Response(status_code=204)
