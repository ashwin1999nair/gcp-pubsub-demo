# Project journal: GCP Pub/Sub exercise

Current state, decisions and session log for this repo.

## NEXT SESSION, START HERE

1. [DONE 2026-11-30] change service-b/main.py httpx timeout from 120.0 to 240.0
2. [DONE 2026-11-30] redeploy service-b with
   --set-env-vars="RESEARCH_API_URL=https://research-api-792429040312.europe-west1.run.app"
   (revision service-b-00003-rsh)
3. [DONE 2026-11-30] raise ack deadline to 300
4. wait 15 minutes for both services to scale to zero. Confirm with a
   "Shutting down" line in research-api's logs.
5. publish ONE message with a topic not used before
6. pass condition is ONE START, tested from cold. Testing warm proves
   nothing, because the failure only occurs on a cold start.

## GCP state

```
Project ID:    research-pubsub-demo
Region:        europe-west1 (use this everywhere, do not mix regions)
Billing:       linked, spend cap enforcement on Cloud Run at EUR 5
APIs enabled:  run, pubsub, artifactregistry, cloudbuild, logging
```

Deployed and working:

- research-api  https://research-api-792429040312.europe-west1.run.app
  The Research Assistant image, deployed unchanged using --port=8000,
  4Gi memory (512Mi default crashes on sentence-transformers), cpu=2,
  timeout=300, --allow-unauthenticated. Verified end to end.
- service-a     https://service-a-792429040312.europe-west1.run.app
  FastAPI publisher. POST /jobs takes {"topic", "n_urls"}, publishes to
  the topic, returns 202 with message_id in under a second. Verified.
- service-b     https://service-b-792429040312.europe-west1.run.app
  Push consumer on POST /push. Decodes the payload, calls research-api
  POST /research with an httpx client (timeout 240s since 2026-11-30),
  logs START, DONE or FAILED, returns 204 on success and 500 on failure
  so Pub/Sub redelivers. Requires RESEARCH_API_URL. Verified end to end.

Pub/Sub:

- topic research-jobs
- subscription research-jobs-sub, push to service-b /push
- ackDeadlineSeconds is 300. Raised from the 10s default to 130 on
  26 Nov, then to 300, applied on 2026-11-30.
- 130 was chosen to sit just above service-b's 120s httpx timeout. That
  margin was too thin; see DECISIONS for the correction. Pub/Sub allows
  up to 600, but a higher value only delays retry when a worker
  genuinely dies.
- no dead letter policy, so deliveryAttempt is never populated and always
  reads 1. Duplicate detection relies on repeated message_id.

## Architecture

```
POST /jobs -> service-a -> topic research-jobs -> push subscription
  -> service-b -> HTTP -> research-api -> LangGraph pipeline
```

## What is left, in order

- 5a. [DONE] Write service-b. Receives the Pub/Sub push envelope, base64-decodes
  message.data, parses the JSON, LOGS IT, returns 204. No research call
  yet. Deploy with `gcloud run deploy service-b --source .`
- 5b. [DONE] Create the push subscription pointing at service-b's URL. Test the
  full path with a fast worker before adding the slow job.
- 5c. [DONE] Change service-b to call research-api. The job becomes 30-40 seconds.
- 6. [IN PROGRESS] Hit the ack deadline problem deliberately and fix it.
  httpx timeout 240 and ack deadline 300 applied on 2026-11-30. Not yet
  verified: needs the cold-start test in NEXT SESSION steps 4-6.
- 7. Idempotency on messageId.
- 8. Cloud Logging - trace one request end to end.
- 9. README, .gitignore, push to GitHub as a new repo.

## Decisions already made, do not re-litigate

- Push subscription, not pull. Pull needs a long-running loop, and Cloud
  Run throttles CPU between requests, so pull fits badly.
- The ack deadline problem is the point of the exercise. The pipeline
  takes 30-40s, the default ack deadline is 10s, so EVERY message gets
  redelivered and the same job runs multiple times, costing multiple
  Gemini calls. With push subscriptions you CANNOT extend the deadline
  per message (modifyAckDeadline is pull-only), so the only lever is the
  subscription-level --ack-deadline.
- Ack deadline history: raised from 10 to 130 on 26 Nov. On 30 Nov,
  after measuring a ~100s cold start on research-api, raised it to 300
  alongside an httpx timeout of 240. Both applied on 2026-11-30.
- Correction to the 130 reasoning. The claim that 130 meant the deadline
  "can never be the binding constraint" was wrong. The deadline clock
  starts at delivery, and service-b has its own cold start (~3s observed)
  before httpx begins its timer. The deadline must exceed service-b's
  cold start plus the httpx timeout, not just the httpx timeout. New
  values: httpx 240, ack deadline 300, giving ~60s headroom instead of the
  ~7s that 250 would have left.
- Two alternatives rejected:
  (a) ack immediately and process in the background, which needs
      CPU-always-on and kills scale-to-zero,
  (b) ack immediately, write a job record, have the client poll.
- Idempotency is still required even with the deadline raised, because
  ack deadlines are not guaranteed without exactly-once delivery, and an
  ack can be lost in transit. In-memory dedupe on messageId is what we
  will build, and the README must say plainly that it is wrong on
  multi-instance Cloud Run and that Firestore or Redis is the real answer.

## Known shortcuts to document honestly in the README

- --allow-unauthenticated everywhere. A real deployment would use a
  service account with the Cloud Run Invoker role for the push
  subscription.
- API keys as plain env vars rather than Secret Manager.
- In-memory idempotency set, broken across instances.
- No job status endpoint. The caller gets a message ID and has no way to
  retrieve the result. Real systems need GET /jobs/{id}, a websocket, or
  an email.
- Ordering is not guaranteed and we are not using ordering keys.
- No dead letter topic, so poison messages retry until expiry.
- infrastructure config lives only in gcloud commands, not in version
  control. The ack deadline, env vars, memory and port settings have no
  file representation. Terraform or Pulumi would fix this.

## Session log

### 2026-11-18

Completed 5a and 5b. service-b deployed, research-jobs-sub created, one
message traced service-a -> Pub/Sub -> service-b (attempt=1, 204). Repo
pushed to GitHub. Broke: service-a GET / returned a set
({"status", "ok"}); fixed to a dict and redeployed.

### 2026-11-26 to 2026-11-27

5c experiment, ack deadline 10s, worker 30-40s:

- one message produced 12 deliveries, roughly every 10-11s, matching the
  10s deadline
- runs slowed from ~20s to 90-107s as up to 10 copies competed on
  research-api with cpu=2. The duplicates caused the slowness that caused
  more duplicates.
- 2 of 12 returned 500 from research-api under load
- 8 distinct report_chars values, so 8 genuinely different reports. Tavily
  returns different URLs per search.
- 9 deliveries completed successfully and ALL 9 ACKS WERE REJECTED. An
  ack_id is invalid once its own deadline has passed, so a late ack counts
  for nothing.
- the loop ended only at delivery 12, a 0.1s semantic cache hit, the only
  response fast enough to ack inside its window
- without that cache hit, no delivery would ever have acked in time. The
  message would have kept redelivering, somewhere between roughly 10,000
  and 60,000 pipeline runs over the 7 day retention period, depending on
  how far push backoff stretched the interval. Only the first ~110
  seconds were observed, during which the interval stayed at 10 to 11
  seconds. The EUR 5 Cloud Run spend cap would not have stopped it,
  because the Gemini key is billed outside this GCP project.

Step 6, ack deadline raised to 130:

- worked as designed. attempt 1 resolved at 120.4s, inside the deadline.
  Never more than one delivery in flight. 12 deliveries became 2.
- the second delivery was NOT a deadline expiry. service-b's httpx client
  timed out at 120s and returned 500, which Pub/Sub correctly retried as a
  transient failure.

Measured from research-api's logs:

- cold start is ~100s: 94s container start and image pull for the 3.46GB
  image, then 6s model load
- plus ~21s pipeline, 121s total. service-b gave up at 120s, missing by
  one second.
- attempt 1's work completed anyway: full pipeline, one Gemini call,
  result cached, 200 returned to a client that had already disconnected.
  A client timeout does not cancel server work.
- attempt 2 was a real run, not cached. research-api logs a [cache] HIT
  line when serving from cache and attempt 2 has none. 19.1s is a
  trustworthy warm-run figure.
- research-api's semantic cache is PER INSTANCE, not shared. During the 5c
  burst three extra instances started, each with its own store and counts
  resetting. Same flaw as the in-memory dedupe planned for step 7, now
  observed rather than assumed.
