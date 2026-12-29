# Project journal: GCP Pub/Sub exercise

Current state, decisions and session log for this repo.

## NEXT SESSION, START HERE

Step 7, idempotency on messageId in Firestore, is deployed and PASSED its
live tests on 2026-12-29 (see session log). Next is step 8, tracing one
request end to end in Cloud Logging.

Open question from 2026-12-29: one cold run took 183.2s, twice the ~90s
the design assumed, because research-api's embed+store took 107.9s.

## GCP state

```
Project ID:    research-pubsub-demo
Region:        europe-west1 (use this everywhere, do not mix regions)
Billing:       linked, spend cap enforcement on Cloud Run at EUR 5
APIs enabled:  run, pubsub, artifactregistry, cloudbuild, logging,
               firestore (2026-12-21)
Firestore:     (default) database, FIRESTORE_NATIVE, europe-west1,
               freeTier true, created 2026-12-21
IAM:           roles/datastore.user on the default compute service
               account 792429040312-compute@developer.gserviceaccount.com,
               project level (see known shortcuts)
```

Deployed and working:

- research-api  https://research-api-792429040312.europe-west1.run.app
  The Research Assistant image, deployed using --port=8000,
  4Gi memory (512Mi default crashes on sentence-transformers), cpu=2,
  timeout=300, --allow-unauthenticated. Verified end to end.
  Live revision research-api-00004-zpn, image research-api:v4 (revision
  created 2026-12-16), which adds the model log line. Request model has
  extra="forbid" (confirmed 2026-12-17 from the live /openapi.json:
  additionalProperties false). History: v1 was the unchanged image from
  8 Nov; v2 (research-api-00002-42k, 2026-12-08) added the Gemini content
  fix.
- service-a     https://service-a-792429040312.europe-west1.run.app
  FastAPI publisher. POST /jobs takes {"topic", "n_urls"}, publishes to
  the topic, returns 202 with message_id in under a second. Verified.
- service-b     https://service-b-792429040312.europe-west1.run.app
  Push consumer on POST /push. Decodes the payload, calls research-api
  POST /research with an httpx client (timeout 240s since 2026-11-30),
  logs START, DONE or FAILED, returns 204 on success and 500 on failure
  so Pub/Sub redelivers. Requires RESEARCH_API_URL. Verified end to end.
  Since 2026-12-17 runs revision service-b-00004-7qw (commit 8bf797b,
  source deploy), which adds REJECTED: 400 and 422 from research-api are
  acked with 204 and dropped. REJECTED path verified 2026-12-17.
  Since 2026-12-17 runs revision service-b-00007-mcn (commit adba8be),
  which also drops payloads that decode to valid JSON but not an object.
  Verified 2026-12-17.
  Since 2026-12-29 runs revision service-b-00008-skn (code from commits
  8e7da46 and 0223e9f), which adds Firestore dedup on messageId and the
  DROPPED keyword. Dedup verified 2026-12-29.
  Live revision is service-b-00010-4s2: same image as 00008-skn, created
  when RESEARCH_API_URL was restored after test 4 on 2026-12-29.

Pub/Sub:

- topic research-jobs
- subscription research-jobs-sub, push to service-b /push
- ackDeadlineSeconds is 300. Raised from the 10s default to 130 on
  26 Nov, then to 300, applied on 2026-11-30.
- 130 was chosen to sit just above service-b's 120s httpx timeout. That
  margin was too thin; see DECISIONS for the correction. Pub/Sub allows
  up to 600, but a higher value only delays retry when a worker
  genuinely dies.
- dead letter policy since 2026-12-17: topic research-jobs-dead-letter,
  max-delivery-attempts 5, retained in pull subscription
  research-jobs-dead-letter-sub (31 days, never expires). Dead letter
  path verified 2026-12-17. deliveryAttempt is now populated (attempt=1
  to 5 observed); before this it always read 1.
- retry policy since 2026-12-17: min 10s, max 600s.
- both subscriptions set to never expire since 2026-12-17.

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
- 6. [DONE] Hit the ack deadline problem deliberately and fix it.
  httpx timeout 240 and ack deadline 300 applied on 2026-11-30. The
  7 Dec cold-start test failed on an unrelated research-api bug (see
  session log), now fixed. Passed from cold on 2026-12-19.
- 7. [DONE] Idempotency on messageId, in Firestore. Infrastructure done
  and code written 2026-12-21. Decision logic unit tested 2026-12-24
  (stage 3a). Deployed and tested live 2026-12-29 (stage 3b).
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
  ack can be lost in transit. Exactly-once delivery is not available on
  push subscriptions.
- Step 7 (2026-12-21) dedupes on messageId in Firestore, collection
  processed_messages. This superseded the earlier plan of an in-memory
  set, which would be wrong on multi-instance Cloud Run: on 26 Nov
  several instances ran copies of one message at once. Default database
  (free quota covers one per project), Native mode, europe-west1
  regional rather than eur3, which costs double per operation.
- Claim is a create-only write, so check and claim are one atomic
  operation. On an existing claim: done -> DUPLICATE, 204; running and
  under 10 min old -> IN_FLIGHT, 500; running and older -> STALE_CLAIM,
  take over and run. 10 min because the longest measured run is 183.2s
  including a cold start (2026-12-29; this said ~90s until then), and
  service-b gives up on a run at its 240s httpx timeout.
- IN_FLIGHT returns 500, not 204. A spurious dead letter is visible and
  recoverable: the message is retained 31 days in
  research-jobs-dead-letter-sub and can be republished. Acking with 204
  and then losing the claim holder to a crash loses the work silently,
  with nothing left to retry it. This is a trade-off chosen, not a
  problem solved (see known shortcuts).
- Release by outcome: 2xx, 400 and 422 mark the claim done; any other
  failure DELETES it, so Pub/Sub's retry is not blocked as IN_FLIGHT by
  our own bookkeeping.
- Firestore errors fail open (DEDUP_ERROR, then run anyway). The dedup
  store is an optimisation and its outage must not become a service
  outage. The worst case is a duplicate run, the old status quo.

## Known shortcuts to document honestly in the README

- --allow-unauthenticated everywhere. A real deployment would use a
  service account with the Cloud Run Invoker role for the push
  subscription.
- API keys as plain env vars rather than Secret Manager.
- The Firestore stale-claim takeover is not atomic. Two duplicates can
  both find a claim older than 10 minutes and both take it over and run.
  Fixing it needs a Firestore transaction. It requires a crash, then two
  concurrent duplicates more than ten minutes later, so it is out of
  scope at this volume. Recorded in a comment in service-b/main.py.
- If marking a claim done fails, it stays "running" and goes stale after
  10 minutes, so a later duplicate would rerun the job. If deleting a
  claim after a failure fails, every retry sees IN_FLIGHT for up to 10
  minutes. With the ~70s of total backoff measured on 17 Dec, all five
  attempts would be used inside that window and the message would be
  dead-lettered without running again.
- An early duplicate, arriving while the original is still running, hits
  IN_FLIGHT on every retry. With the ~70s of total backoff measured on
  17 Dec and runs of up to 90s, all five delivery attempts can be used
  before the original finishes, so a job that completed successfully can
  still produce a dead letter. No work is lost: the original run
  completes and marks the claim done; what reaches the dead letter topic
  is a copy of the message. Caution: a dead letter gets a NEW messageId
  (observed 17 Dec), so republishing this one would NOT be deduped and
  would rerun a completed job. Check processed_messages for the original
  before republishing. Mitigation if it ever matters: raise
  max-delivery-attempts, or lengthen min-retry-delay so the attempts
  outlast a cold-start run.
- service-b's direct dependencies are pinned, but google-cloud-firestore's
  transitive ones (grpcio, protobuf, google-api-core) are not.
- No job status endpoint. The caller gets a message ID and has no way to
  retrieve the result. Real systems need GET /jobs/{id}, a websocket, or
  an email.
- Ordering is not guaranteed and we are not using ordering keys.
- Dead letter topic added 2026-12-17, but nothing alerts on it. A
  dead-lettered message sits in research-jobs-dead-letter-sub until
  someone looks.
- infrastructure config lives only in gcloud commands, not in version
  control. The ack deadline, env vars, memory and port settings have no
  file representation. Terraform or Pulumi would fix this.
- roles/datastore.user is granted project-wide to the default compute
  service account (2026-12-21), so service-a and research-api also get
  Firestore read and write access although neither needs it. Fix:
  give service-b a dedicated service account with datastore.user
  granted to it alone, then REMOVE the project-level binding on the
  default compute account. Without the removal the fix is cosmetic and
  the broad grant stays in place.
- research-assistant's requirements.txt has no version pins
- when the claim decision fails open (DEDUP_ERROR op=decide, a claim
  document whose claimed_at is an unexpected type), owned is False, so
  the bad document is never repaired, marked done or released. Dedup is
  then off for that message for good: every duplicate delivery also fails
  open and reruns the pipeline. A run that succeeds returns 204 and ends
  it; a run that fails is retried, and each retry reruns, up to the
  five-delivery dead letter cap. So one malformed claim document costs up
  to five full pipeline runs, not one. Worst case, this is the
  pre-step-7 status quo for that one message.
- scale-to-zero means a latent break produces no error signal until the
  next request. Zero errors and zero requests look identical on a
  dashboard.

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

### 2026-12-07 to 2026-12-08 (corrected 2026-12-15 from Cloud Logging)

Cold-start test for step 6 FAILED, but not for a timeout reason.
research-api returned 500 on every /research request.

Cause:

- gemini-2.5-flash was retired on 1 December 2026. Requests naming it now
  silently run on gemini-3.5-flash-lite. No error and no 404: the model
  string stayed valid and was quietly repointed.
- The new model returns AIMessage.content as a list of typed content
  blocks instead of a plain string. ResearchResponse.report is declared
  as str, so building it raised a Pydantic ValidationError. The pipeline
  itself completed; only the final response construction failed.
- No code change and no redeploy on our side. The container image (v1)
  had been unchanged since 8 Nov.

Dates, established from Cloud Logging on 15 Dec:

- last successful request 27 Nov 00:01:53, HTTP 200
- no requests at all between 27 Nov 00:01:53 and 7 Dec 23:20:01
- first 500 at 7 Dec 23:20:01
- so the break was latent from 1 December and first observed on
  7 December. There were no failing requests in between because there
  was no traffic at all. On a scale-to-zero service, zero errors and zero
  requests look identical on a dashboard. Error-rate monitoring would
  never have fired. The only thing that surfaced this was sending a
  request by hand.
- the 1 December date comes from Google's deprecation schedule, not from
  these logs. The logs are silent in that window and cannot date the
  reroute.

Cache poisoning, visible in the request timestamps:

- first failure 23:20:01, second 23:21:14, a 73 second gap: the first
  request ran the whole pipeline including cold start. Its logged
  latency is 72.06s, and Cloud Run request log timestamps are arrival
  times: read as response times, it would have started at 23:18:49,
  before the first delivery at 23:19:58. It ended at 23:21:13.5 and the
  redelivery arrived 1.1s later.
- every request after that has a latency of 0.02 to 0.03s, the cache hit
- spacing between retries: about 0.6s at first (151 of 271 retries in
  23:21 and 23:22, median 0.60s), then push backoff stretched it: median
  ~1.3s in 23:23 to 23:24, ~4.5 to 6.7s from 23:25 on, longest 20.2s.
  Mean over all 271 gaps 2.17s.
- of that spacing, 0.02s is research-api serving the cached failure
  (measured). The remainder is service-b handling the push, calling
  research-api and returning 500, plus Pub/Sub's redelivery turnaround.
  Those two were not measured separately, so the split between our code
  and Pub/Sub is unknown.
- research-api cached the result BEFORE validating it, so the invalid
  object was stored on the first run and served to every retry
- one message delivered 272 times in 11 minutes, on a single Gemini call.
  If research-api had started a second instance its cache would have
  been empty and each delivery would have run the full pipeline.
- service-b correctly returned 500 and Pub/Sub correctly retried, but
  this was a poison message: every retry failed identically
- stopped with: gcloud pubsub subscriptions seek research-jobs-sub
  --time=2026-12-07T23:30:00Z
- a dead letter topic would have capped this at 5 deliveries (the
  minimum max-delivery-attempts)

Timing measured from the first delivery, which ran the full pipeline and
only failed while building the response, so it is valid:

- research-api cold start 64.3s this time (request arrival to first
  pipeline log line), against ~100s on 26 Nov. Cold start varies widely.
- httpx call 72.9s against the 240s timeout, 167s spare
- delivery to response 75.3s against the 300s ack deadline, 225s spare
- so the 240/300 sizing is supported, though step 6 is still not passed.
  One sample with a fast cold start; on 26 Nov's ~121s the spare would
  be ~119s and ~176s.

Fixes in research-assistant, 4 commits pushed, CI green, 20 tests:

- agents/content.py extract_text normalises str, list of str, and list
  of dicts, taking text from type == "text" blocks and discarding
  thinking blocks. Raises on empty output. In its own module because
  importing synthesis_agent loads the embedding model.
- main.py builds and validates ResearchResponse before writing to the
  cache, so nothing invalid can be stored. Cache-hit path left alone:
  once nothing invalid can be stored, nothing invalid can be served.
  That holds only while this process is the cache's sole writer.
  retrieved_chunks is still stored from the raw result, so it is not
  covered by that validation.
- 6 unit tests covering every content shape including the nested
  signature seen on 7 Dec.
- 1 import smoke test that loads main. It would NOT have caught this
  outage, which happened at request time; it guards against broken
  imports from unpinned rebuilds.

Redeployed research-api as revision research-api-00002-42k, image v2,
built with Cloud Build from Dockerfile.api in 10m50s. Deployed by image,
so port, memory, cpu, timeout and env vars carried over. Direct warm
test returned a 3283 character report in 17.8s. Warm because the
deploy had started an instance 80s earlier.

Rebuilt with unpinned dependencies: requirements.txt pins nothing, so
the rebuild pulled whatever was latest. Pin the 16 direct dependencies
before the next rebuild.

Temperature is ignored:

- sampling parameters are deprecated and ignored on current Gemini
  models, including gemini-3.5-flash-lite. The API still accepts
  temperature and it has no effect. Future models are expected to
  reject it with HTTP 400.
- this is a model-side change, not a langchain-google-genai change.
- any eval run varying temperature would be measuring noise.

DECISIONS: do not record pinning as the fix for this. The reroute
happened server side, keyed off the model string. No dependency pin
could have prevented it. A model string is not a version pin: it is a
label the provider can repoint, and when they do, the code keeps running
and returns something different. Pin dependencies for other reasons.

### 2026-12-17

Permanent vs transient failures in service-b, and a dead letter topic.
No build or deploy this session.

service-b code (commit 8bf797b, NOT YET DEPLOYED, so the running
revision still returns 500 on every failure):

- research-api now has extra="forbid" on its request model, so a request
  with an unrecognised field returns 422 instead of having the field
  silently dropped. Under the old service-b that message would retry for
  the full 7-day retention: a poison message, the 7 Dec pattern.
- httpx.HTTPStatusError is now caught separately. 400 and 422 mean the
  message itself is malformed and will never succeed: logged as REJECTED
  with status and response body (truncated to 500 chars), then 204 to
  ack and drop.
- every other HTTP error, including other 4xx, still logs FAILED and
  returns 500. 401, 403 and 404 mean the system is misconfigured and the
  message is fine, so acking them would silently drain the queue during
  a recoverable outage. 408 and 429 are transient by definition. The
  distinction is whether the message is wrong or the system is wrong,
  not the status class.
- timeouts, connection errors and anything else stay 500.
- REJECTED was chosen over a keyword containing FAILED so that grepping
  FAILED does not mix the two cases.

Dead letter topic, gcloud only:

- created topic research-jobs-dead-letter
- created pull subscription research-jobs-dead-letter-sub on it,
  --expiration-period=never, message retention 31 days. A dead letter
  subscription is idle by nature, so the default 31-day inactivity TTL
  would delete it. A dead-lettered message is the record of a failure,
  and 7 days is not long enough to be sure of noticing it.
- attached the dead letter policy to research-jobs-sub,
  max-delivery-attempts 5 (the minimum)
- granted the Pub/Sub service agent
  service-792429040312@gcp-sa-pubsub.iam.gserviceaccount.com
  roles/pubsub.publisher on research-jobs-dead-letter and
  roles/pubsub.subscriber on research-jobs-sub, both at resource level.
  Without these the policy is attached but forwards nothing.
- set research-jobs-sub to --expiration-period=never. It had a 31-day
  inactivity TTL. There was an 11-day publish gap between 26 Nov and
  7 Dec, so this was reachable. If it fired, service-a would keep
  returning 202 and the messages would go to a topic with no
  subscription, processed by nothing.

Retry policy on research-jobs-sub, --min-retry-delay=10s
--max-retry-delay=600s:

- without it, push backoff spaced retries ~0.6 to 1.3s apart (7 Dec), so
  5 attempts would be used in a few seconds and a recoverable message
  would be dead-lettered.
- it does NOT help with cold starts. A cold start is a slow response,
  not a fast failure: service-b waits up to 240s and a ~100s cold start
  fits inside that, and an attempt that runs past 240s was already
  spread out by its own duration.
- what it protects against is fast failures: research-api returning 503
  during a deploy or under overload, or crashing quickly. Two such 500s
  occurred on 26 Nov under load.
- 600s will rarely bind. Five attempts means four waits. The original
  estimate assumed doubling from 10s (10 + 20 + 40 + 80, about 150s).
  SUPERSEDED by the measurement later the same day (see the dead letter
  test below): the waits were 12.6, 17.9, 21.0 and 19.0s, about 70s in
  total. No doubling was observed. One sample.
- for a 7 Dec style poison message this means 5 deliveries, then
  dead-lettered. Measured: about 70s of backoff plus about 24s before
  the forward, so roughly 1.5 minutes for a fast-failing message. Previously there was no cap and it
  reached 272 deliveries in 11 minutes before being stopped by hand.

Final state of research-jobs-sub (gcloud describe):

```
ackDeadlineSeconds: 300
deadLetterPolicy:
  deadLetterTopic: projects/research-pubsub-demo/topics/research-jobs-dead-letter
  maxDeliveryAttempts: 5
expirationPolicy: {}
messageRetentionDuration: 604800s
pushConfig:
  pushEndpoint: https://service-b-792429040312.europe-west1.run.app/push
retryPolicy:
  maximumBackoff: 600s
  minimumBackoff: 10s
state: ACTIVE
```

Not yet verified:

- the REJECTED path: needs service-b deployed, then a message with an
  extra field. Pass is one REJECTED line and no redelivery.
- the dead letter path: a message that fails fast with 500 should show
  attempt=1 to 5 in service-b's logs, then appear in
  research-jobs-dead-letter-sub (gcloud pubsub subscriptions pull
  research-jobs-dead-letter-sub --limit=5).
- deliveryAttempt is only populated when a dead letter policy exists, so
  attempt= in service-b's logs should now count up instead of always
  reading 1. All 272 deliveries on 7 Dec logged attempt=1.
- the push subscription has no oidcToken, so service-b accepts
  unauthenticated pushes. Already listed as a known shortcut.

Later on 2026-12-17: deployed and tested the REJECTED path.

- deployed service-b with `gcloud run deploy service-b --source .
  --region=europe-west1`, same method as before (image in the
  cloud-run-source-deploy registry). Revision service-b-00004-7qw.
  RESEARCH_API_URL, memory, cpu and timeout carried over. requirements.txt
  is unpinned, so this build pulled current fastapi, uvicorn and httpx.
- published directly to the topic, not through service-a, whose
  JobRequest model would strip the unknown field:
  `gcloud pubsub topics publish research-jobs --message='{"topic": "test
  rejected path", "n_urls": 3, "bogus_field": 1}'`, message_id
  23843775922739420.
- result, PASSED:

```
01:44:34.517 START message_id=23843775922739420 attempt=1 topic='test rejected path'
01:44:34.761 REJECTED message_id=23843775922739420 attempt=1 after 0.2s status=422 body='{"detail":[{"type":"extra_forbidden","loc":["body","bogus_field"],"msg":"Extra inputs are not permitted","input":1}]}', dropping
```

- service-b /push returned 204 in 0.25s. research-api /research returned
  422 in 0.005s. No redelivery of that message_id over the following
  ~90s, which is well past the 10s minimum retry delay.
  research-jobs-dead-letter-sub pulled 0 items.
- attempt=1 does NOT prove deliveryAttempt is now populated. A real first
  delivery and the code's fallback both log 1. Only an attempt=2 or
  higher, from the dead letter test, will show it.
- research-api was warm for this test because Claude Code's own check
  cold-started it: GET /openapi.json at 01:39:28, user agent curl/8.4.0,
  run to confirm extra="forbid" before the deploy. No unknown caller.
- this was first misreported as an unexplained /research call. Cause: in
  Cloud Logging the : operator matches substrings, and the hostname
  https://research-api-... contains the string /research, so
  requestUrl:"/research" matched every request to that service
  regardless of path. The equivalent /push filter on service-b worked
  only by luck, because that hostname does not contain /push. Anchor
  path filters to the path, for example requestUrl=~"\.run\.app/research".
- that GET took 65.6s, a clean cold-start measurement: /openapi.json does
  no pipeline work, so it isolates container start from pipeline time.
  Alongside the others:
  - 26 Nov: ~100s (94s container start and image pull, 6s model load)
  - 7 Dec: 64.3s (request arrival to first pipeline log line)
  - 17 Dec: 65.6s (request arrival to /openapi.json response, image v4)
  The last two agree. They measure slightly different end points and
  ran on different images, so read them as the same order of magnitude
  rather than a match to the second.

Later on 2026-12-17: dead letter path tested. PASSED.

Method: no payload makes research-api return a fast 5xx (malformed
payloads get 422, which service-b now drops), so service-b was pointed
at a path that does not exist on research-api, giving a fast 404 that
service-b turns into 500:

```
gcloud run services update service-b --region=europe-west1 --update-env-vars=RESEARCH_API_URL=https://research-api-792429040312.europe-west1.run.app/dlq-test
gcloud pubsub topics publish research-jobs --message='{"topic": "test dead letter path", "n_urls": 3}'
gcloud run services update service-b --region=europe-west1 --update-env-vars=RESEARCH_API_URL=https://research-api-792429040312.europe-west1.run.app
```

- broken revision service-b-00005-5ml. Reverted as service-b-00006-bqz,
  confirmed by describe: RESEARCH_API_URL =
  https://research-api-792429040312.europe-west1.run.app, 100% traffic.
- message_id 23841213051355879, published 02:01:36.682. No Gemini or
  Tavily cost: research-api only served 404s.

The five deliveries (Cloud Run request log arrival times, service-b
/push):

```
attempt  arrival        status  latency
1        02:01:37.309   500     62.33s   (research-api cold start)
2        02:02:52.275   500     0.04s
3        02:03:10.262   500     0.05s
4        02:03:31.263   500     0.04s
5        02:03:50.315   500     0.03s
```

Each logged FAILED ... (HTTPStatusError status=404) with attempt=1 to 5,
so deliveryAttempt is now real. This settles what the REJECTED test
could not.

Measured backoff, from service-b's 500 response to the next delivery
arriving:

```
after attempt 1:  12.6s
after attempt 2:  17.9s
after attempt 3:  21.0s
after attempt 4:  19.0s
total:            ~70.5s
```

- this replaces the 10 + 20 + 40 + 80 estimate. The waits rose from
  about 13s to about 20s and then stopped rising. No doubling. Why it
  levels off at about 20s is not known: Google does not document the
  push backoff curve. One sample, so do not treat 20s as a constant.
- 600s did not bind, as expected.
- arrival to arrival gaps were 75.0, 18.0, 21.0 and 19.1s; the first
  includes attempt 1's 62.3s cold-start wait.
- the dead-lettered message was published to research-jobs-dead-letter
  at 02:04:14.340, 24.0s after attempt 5's 500. Total from publish to
  dead-lettered: 157.7s, of which ~62s was research-api's cold start.

In research-jobs-dead-letter-sub (pulled without ack, so it stays as
the record):

- a NEW messageId, 23841608208778270. The original message_id is not
  carried over, so correlating a dead letter back to service-b's logs
  needs the payload or the publish time.
- attributes: CloudPubSubDeadLetterSourceDeliveryCount 5,
  CloudPubSubDeadLetterSourceSubscription research-jobs-sub,
  CloudPubSubDeadLetterSourceTopicPublishTime 2026-12-17T02:01:36.682.
- data decodes to the original payload.

Also measured: research-api cold start of 61.7s on attempt 1 (POST to a
404 path, no pipeline work), consistent with 65.6s and 64.3s.

The 404 path being retried rather than dropped is the intended behaviour
from the 400/422 decision: 404 means the system is misconfigured, as it
was here by design.

Later on 2026-12-17: non-object payload fix. PASSED.

- bug: a message whose data was valid JSON but not an object ([],
  "string", 42) crashed at payload.get("topic") before START was
  logged. FastAPI returned a bare 500 with nothing explaining it, and
  Pub/Sub retried until the dead letter policy stopped it at 5.
- fix (commit adba8be): after json.loads, if the result is not a dict,
  log "message <id> payload is not a JSON object (<type>), dropping" and
  return 204. Same place and wording as the decode failure, before
  START. A decodable payload of the wrong shape is as unprocessable as
  an undecodable one.
- deployed by source deploy as revision service-b-00007-mcn.
  RESEARCH_API_URL confirmed unchanged by describe.
- test: `gcloud pubsub topics publish research-jobs --message='[]'`,
  message_id 23839972616667940.

```
02:14:11.625  /push 204 in 0.010s (service-b-00007-mcn)
02:14:11.641  message 23839972616667940 payload is not a JSON object (list), dropping
```

- one delivery, no redelivery. Checked about 80s later, past the 10s
  minimum retry delay; the instance shut down idle at 02:15:11 with no
  further /push requests.
- research-jobs-dead-letter-sub still holds only the earlier dead letter
  test message (messageId 23841608208778270). Nothing new.
- research-api was not called.
- the drop line, like the existing decode-failure line it copies, has no
  leading keyword such as REJECTED or DROPPED, so it is not greppable
  the way START, DONE, FAILED and REJECTED are. FIXED 2026-12-24 (commit
  0223e9f, not yet deployed): all three drop paths (no data, undecodable,
  not an object) now start with DROPPED. Grep for DROPPED, not
  "dropping": the REJECTED line still ends in ", dropping".

### 2026-12-19

Step 6 cold-start test. PASSED.

Idle check before publishing, Cloud Logging only, no request to any
service:

- zero requests in the hour before publish to research-api /research
  and service-b /push (path-anchored: requestUrl=~"\.run\.app/research",
  requestUrl=~"\.run\.app/push"), and zero requests on any path to
  research-api, service-b or service-a.
- latest lines in both services were shutdowns: research-api
  2026-12-17 03:21:49, service-b 2026-12-17 02:47:34. About 46 hours idle.

Published one message through service-a:

```
POST /jobs {"topic": "cold start verification December 2026", "n_urls": 3}
202 {"status":"accepted","message_id":"23861654689107621"}
```

All times below are from Cloud Logging (UTC). The local machine clock
read about 19s behind GCP, so curl-side timestamps were not used.

Request log (arrival time, status, latency):

```
01:07:58.976  service-a     POST /jobs      202  4.54s   (service-a cold start)
01:08:04.554  service-b     POST /push      204  86.07s
01:08:07.832  research-api  POST /research  200  82.57s
```

service-b:

```
01:08:07.465  START message_id=23861654689107621 attempt=1 topic='cold start verification December 2026'
01:09:30.801  DONE message_id=23861654689107621 attempt=1 in 83.3s report_chars=4391 sources=3
```

Results:

- pass condition met: exactly one START and one DONE. Rechecked at about
  01:16, past the 01:13:04 ack deadline: still one /push request, one
  START, one DONE.
- no FAILED, REJECTED or drop lines (there is no DROPPED keyword in the
  code; the drop paths log "dropping", searched for that). No 5xx from
  any of the three services.
- publish to DONE: 91.8s from service-a's request arrival, 87.3s from
  the 202 being returned. Pub/Sub delivered about 1.0s after the 202.
- service-b cold start: 2.9s (/push arrival to START).
- research-api cold start: about 59 to 60s. Request latency 82.57s,
  pipeline 23.6s (startup probe success to the 200 line), so about 59.0s
  of cold start. 59.4s from arrival to startup probe success, 60.3s from
  arrival to the first pipeline log line (the same end point as 7 Dec's
  64.3s). Breakdown: instance start to first import output 52.8s, then
  about 6.6s model load to app ready.
- research-api pipeline: search 0.7s, scrape 1.6s, embed+store 2.5s,
  retrieve 0.0s, gemini 18.5s.
- cold starts so far: ~100s (26 Nov), 64.3s (7 Dec), 65.6s and 61.7s
  (17 Dec), ~59 to 60s (19 Dec). 46 hours idle did not reproduce the
  26 Nov image pull. The ~100s case has been measured once and not
  since.

Headroom, measured:

- httpx call 83.3s against the 240s timeout: 156.7s spare.
- delivery to response 86.07s against the 300s ack deadline: 213.9s
  spare.
- 26 Nov's margin was 1s (121s against a 120s timeout). This run is one
  sample with a fast cold start. NOT measured, extrapolated: with the
  26 Nov ~100s cold start the httpx call would be about 124s (116s
  spare) and delivery to response about 127s (173s spare). research-api's
  cold start would need to exceed about 216s before the httpx timeout
  binds.
- QUALIFIED 2026-12-29: this was a fast run, NOT the worst case. On
  29 Dec the httpx call took 183.2s (56.8s spare) with a normal ~62s cold
  start, because embed+store took 107.9s. Pipeline work alone was about
  121s, against 23.6s here. NOT measured, extrapolated: that pipeline
  plus a 26 Nov ~100s cold start is about 221s, leaving about 19s, and
  the httpx timeout would bind at a cold start of about 119s, not 216s.
  The timeout stays at 240s. See the 2026-12-29 entry.

Other readings:

- [model] requested=gemini-3.5-flash returned=gemini-3.6-flash MISMATCH,
  unchanged from the last reading.
- attempt=1. Consistent with deliveryAttempt being populated, which the
  17 Dec dead letter test proved (attempt=1 to 5), but this log line
  alone cannot show it: a real first delivery and the code's fallback
  both print 1.
- research-api cached the result (1 entry), per instance as before.

### 2026-12-21

Step 7, stage 1 (infrastructure) and stage 2 (code). Not deployed.

Stage 1:

- no App Engine app in the project, so nothing forced a multi-region
  location. No Firestore database existed.
- enabled firestore.googleapis.com.
- created the default database:
  `gcloud firestore databases create --project=research-pubsub-demo
  --database="(default)" --location=europe-west1 --type=firestore-native`
  describe: type FIRESTORE_NATIVE, locationId europe-west1,
  concurrencyMode PESSIMISTIC, freeTier true.
- granted roles/datastore.user at project level to
  792429040312-compute@developer.gserviceaccount.com, the account
  service-b runs as (see known shortcuts: too broad).

Stage 2, service-b:

- async client verified by installing google-cloud-firestore 2.34.3 and
  inspecting it: google.cloud.firestore.AsyncClient. create, get,
  update and delete on AsyncDocumentReference are coroutine functions,
  so the claim does not block the event loop.
- claim placed after the three payload drop checks and before START, so
  a dropped malformed message leaves no claim. Dedup is skipped when
  messageId is missing, since every such message would otherwise share
  the "unknown" document.
- 5s timeout on every Firestore call so a slow Firestore fails open
  quickly instead of adding latency.
- new log keywords, each with message_id: DUPLICATE, IN_FLIGHT,
  STALE_CLAIM, and DEDUP_ERROR for the fail-open path.
- requirements.txt pinned to the versions in the running image
  (fastapi 0.168.1, uvicorn 0.58.0, httpx 0.29.0, read from the Cloud
  Build log of build 2c2ee841, whose digest matches revision
  service-b-00007-mcn), plus google-cloud-firestore 2.34.3.

Live checks against the (default) database, throwaway document id,
deleted afterwards:

- a second create on the same document id raised
  google.api_core.exceptions.AlreadyExists, code 409. The claim is
  atomic.
- claimed_at comes back as google.api_core.datetime_helpers.
  DatetimeWithNanoseconds, timezone-aware UTC. Subtracting it from a
  naive datetime.now() raised TypeError: can't subtract offset-naive and
  offset-aware datetimes. The code uses datetime.now(timezone.utc).
- the computed age was -21s because this laptop's clock runs about 20s
  behind GCP. That shows the stale check really does cross two clocks.
  A negative age is under 10 minutes, so it lands on IN_FLIGHT.
- run locally with a short-lived gcloud access token; no Application
  Default Credentials on this machine.

Not deployed. Stage 3 is the test, still to be designed.

### 2026-12-24

Step 7, stage 3a: unit tests for the claim decision. No Firestore, no
network, no deploy. Commit 0223e9f.

- extracted the decision on an existing claim into service-b/claims.py:
  decide_existing_claim(existing, now) is a pure function returning
  (DUPLICATE, IN_FLIGHT or STALE, age). No I/O and no logging;
  claim_message keeps the Firestore calls and the log lines. A separate
  module rather than main.py, because importing main reads
  RESEARCH_API_URL and imports the Firestore client. Same reason as
  agents/content.py in research-assistant.
- behaviour pinned by the tests: done is DUPLICATE whatever its age; any
  other status, including missing or unknown, is decided by age; under
  10 minutes is IN_FLIGHT, exactly 10:00 and older is STALE; claimed_at
  missing or None is STALE (a claim with no time could never age out);
  claimed_at in the future (clock skew) gives a negative age and is
  IN_FLIGHT; an empty document is STALE; a naive now or a string
  claimed_at raises TypeError.
- 15 tests in service-b/tests/test_claims.py, all timezone-aware, 0.03s.
- pytest.ini (pythonpath = ., testpaths = tests) and tests/ match
  research-assistant. pytest==9.1.1 lives in requirements-dev.txt
  (-r requirements.txt plus pytest), so it stays out of the image.
  research-assistant puts pytest in requirements.txt; that part was not
  copied.
- Dockerfile now copies claims.py. Without it the deploy would fail with
  ModuleNotFoundError. Any new module must be added there.
- the decision call is now fail-open like every other step in the dedup
  path: an exception logs DEDUP_ERROR op=decide and returns RUN, False.
  Before, an unexpected claimed_at type raised an uncaught TypeError and
  /push returned a bare 500. See known shortcuts for what fail-open costs
  here.
- the stale takeover writes takeover_fields(attempt, SERVER_TIMESTAMP),
  which also resets status to "running". Before, a takeover left an
  unexpected status in place.
- the three drop paths log DROPPED message_id=... attempt=... with the
  reason, so every lifecycle event has a keyword for step 8's trace.

What the tests do NOT prove (both need a mock or a live check):

- that claim_message actually passes takeover_fields to doc.update. The
  test only checks what takeover_fields returns.
- that the op=decide catch behaves as intended. The test only shows the
  pure function still raises; the catch in main.py is not exercised.

Local setup: service-b/venv (gitignored), installed with
python -m pip install -r requirements-dev.txt.

### 2026-12-29

Step 7, stage 3b: deployed service-b and tested dedup live. PASSED.

Deployed with `gcloud run deploy service-b --source .
--region=europe-west1` as revision service-b-00008-skn, Ready, 100%
traffic. RESEARCH_API_URL unchanged. processed_messages was empty before
the tests, and no service had received a request since 19 Dec.

KNOWN LIMITATION: tests 1 to 4 POST directly to /push and bypass Pub/Sub
entirely, so they test service-b's logic, not Pub/Sub's redelivery
behaviour. That half was proven on 17 December.

All times are Cloud Logging or Firestore server times (UTC).

Test 0, happy path through service-a. PASSED.

```
01:23:44.450  START message_id=23544155369561533 attempt=1 topic='tidal energy projects in Ireland'
01:26:47.624  DONE message_id=23544155369561533 attempt=1 in 183.2s report_chars=3733 sources=3
```

- /push returned 204. No DEDUP_ERROR lines, so Firestore was really used
  and the path did not just fail open.
- document: absent, then running (claimed_at 01:23:44.404), then done
  (completed_at 01:26:47.643). topic and attempt=1 populated.

Test 1, sequential duplicate. PASSED.

```
01:27:11.531  DUPLICATE message_id=23544155369561533 attempt=2 already done, acking
```

- /push returned 204 in 0.07s. No START. research-api's request log is
  empty for that window. The document's update_time did not change.
- the envelope was rebuilt, not captured: service-b does not log
  envelopes. Same messageId, same data bytes; publishTime is approximate
  and deliveryAttempt was set to 2. The handler does not read publishTime.

Test 2, concurrent duplicate, second POST about 2s after the first.
PASSED.

```
01:27:51.551  START message_id=manual-test2-20261229 attempt=1 topic='history of the Antikythera mechanism'
01:27:53.584  IN_FLIGHT message_id=manual-test2-20261229 attempt=2 claimed 2s ago by attempt=1, retry later
01:28:09.739  DONE message_id=manual-test2-20261229 attempt=1 in 18.2s report_chars=4071 sources=3
```

- the duplicate got 500 in 0.05s, the original 204. research-api received
  one request. The duplicate did not modify the claim.

Test 3, stale claim takeover. Seeded by hand: status running, claimed_at
11 minutes in the past, attempt 1. PASSED.

```
01:28:41.092  STALE_CLAIM message_id=manual-test3-20261229 attempt=2 claim age=661s by attempt=1, taking over
01:28:41.114  START message_id=manual-test3-20261229 attempt=2 topic='how sourdough starter fermentation works'
01:28:56.961  DONE message_id=manual-test3-20261229 attempt=2 in 15.8s report_chars=4246 sources=3
```

- during the run: status running, claimed_at 01:28:41.099, attempt 2, so
  takeover_fields does reach doc.update. Ended as done.
- it cannot show that status was RESET, because it was seeded as running
  already.

Test 3b, added to close that gap. Seeded with status "crashed", and sent
with an extra field so research-api answers 422 and no Gemini call is
made. PASSED.

```
01:28:41.085  STALE_CLAIM message_id=manual-test3b-20261229 attempt=2 claim age=661s by attempt=1, taking over
01:28:41.099  START message_id=manual-test3b-20261229 attempt=2 topic='takeover status reset check'
01:28:41.158  REJECTED message_id=manual-test3b-20261229 attempt=2 after 0.1s status=422
```

- a Firestore point-in-time read at the START timestamp shows status
  running, attempt 2: reset from "crashed" before the run. Ended as done,
  which also exercises marking a REJECTED message done.

This settles the first item stage 3a could not prove (takeover_fields
reaches doc.update). Still NOT exercised live: every DEDUP_ERROR
fail-open path including op=decide (and op=release, a release that itself
fails; the normal release is test 4 below), and two duplicates racing for the same new claim (test 2's were 2s apart).

The 183.2s run in test 0:

- cold start about 62s, as usual. embed+store took 107.9s, against 2.5s
  on 19 Dec and 4.7s and 2.7s in tests 2 and 3 on the same instance.
- cause not established. One of the three pages was a rvo.nl file under
  /sites/default/files, so a very large document is the likely suspect.
- headroom that run: 56.8s to the 240s httpx timeout, 116.5s to the 300s
  ack deadline. On 19 Dec it was 156.7s and 213.9s. NOT measured,
  extrapolated: with the 26 Nov ~100s cold start it would have been about
  221s, 19s from the httpx timeout.
- the IN_FLIGHT shortcut above assumes runs of up to 90s. Longer runs
  make it more likely that an early duplicate uses all five attempts and
  is dead-lettered.

Test 4, releasing the claim after a failure. PASSED.

RESEARCH_API_URL was pointed at .../dlq-test, env var only (revision
service-b-00009-qk5, same image), so research-api answered 404. The same
messageId was then POSTed to /push three times: twice while broken, once
after restoring the URL.

```
01:37:49.738  START message_id=manual-test4-20261229 attempt=1 topic='how lighthouse Fresnel lenses work'
01:37:49.985  FAILED message_id=manual-test4-20261229 attempt=1 after 0.2s (HTTPStatusError status=404)
01:37:51.257  START message_id=manual-test4-20261229 attempt=2 topic='how lighthouse Fresnel lenses work'
01:37:51.292  FAILED message_id=manual-test4-20261229 attempt=2 after 0.0s (HTTPStatusError status=404)
01:38:15.413  START message_id=manual-test4-20261229 attempt=3 topic='how lighthouse Fresnel lenses work'
01:38:32.560  DONE message_id=manual-test4-20261229 attempt=3 in 17.1s report_chars=3948 sources=3
```

- attempts 1 and 2 returned 500, attempt 3 returned 204. No IN_FLIGHT and
  no DEDUP_ERROR.
- document: absent; running, attempt 1, claimed_at 01:37:49.715; deleted;
  running, attempt 2, claimed_at 01:37:51.233; deleted; running, attempt
  3, claimed_at 01:38:15.389; done. The first two running states come from
  point-in-time reads at the START timestamps.
- restored as revision service-b-00010-4s2. describe shows
  RESEARCH_API_URL =
  https://research-api-792429040312.europe-west1.run.app, 100% traffic.
- the comment fix in claims.py (commit 722f46c) is not in the running
  image. It changes no behaviour, so it was not worth a rebuild.

Four Gemini calls in total. The five processed_messages documents are
kept as evidence.
