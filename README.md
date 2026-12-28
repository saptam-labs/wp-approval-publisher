# wp-approval-publisher

A small Python service that publishes a same-day news article through a site's
own admin UI, and only after a person has approved it. How many a day is a number
in a config file, not a property of the code.

It is built for a small news desk that publishes a handful of stories a day and
wants the scheduling to keep working when nobody is at the keyboard. A job store
holds every article and every state change, a scheduler picks the next slot, a
human taps approve in Telegram, and a headless browser fills in the site's admin
form with a dedicated profile.

It exists because general-purpose agent runtimes are the wrong shape for this
job. They need over a gigabyte before they open a browser, they let page content
share a context with instructions, and they spend model tokens on every step.
This is one Python process, one model call per article, no inbound port, and a
hard line between the article text and anything that can act.

Nothing here is a fork. The only idea taken from OpenClaw is a dedicated,
persistent browser profile that never touches a personal one.

## Configured by one number

This is not a fifteen-a-day tool. It is a tool that does whatever number you set.

`articles_per_day` in `config/publisher.ini` decides three things at once: the
slot spacing (1440 / n minutes, never less than 5), the slots for the day, and
the queue and approval targets the scheduler aims at. The nightly report reads
the same number. Nothing about volume, timing or the rules is hardcoded.

| `articles_per_day` | Slot spacing | What it means |
| --- | --- | --- |
| 5 | every 288 minutes | five stories a day, hours apart |
| 15 | every 96 minutes | the default |
| 30 | every 48 minutes | a busy desk, still inside the same gap rules |

The same code runs all three. There are tests that change the number and check
that the slots, the queue targets and the report move together, so the schedule
cannot quietly drift from the setting.

## What it does, end to end

1. **Source.** Pulls candidate stories from Google News RSS, keeps only items
   published inside the current portal day (05:30 to 05:30 IST), drops anything
   already seen, scores what is left on brand and topic, and filters titles that
   are near-duplicates of each other.
2. **Draft.** One model call. A fixed instruction block, article facts passed as
   a separate `DATA` block. The reply is parsed as JSON into fields and then
   checked in code by `rules.py`, which holds the writing rules as validators
   rather than as prose in a prompt.
3. **Gate.** An AI-detector score under the configured threshold (20 by default).
   Either a configured detector URL or a score typed in Telegram.
4. **Image.** Searches Wikimedia Commons and Openverse for a relevant photo,
   keeps only CC0 or public domain, prefers landscape, downloads a 1600px
   rendition rather than the original, and records the credit line in plain text
   with no link. If nothing relevant comes back, the job waits for a person
   instead of publishing a guess.
5. **Approve.** The draft goes to Telegram with headline, body, category and
   image. Nothing publishes without a tap.
6. **Publish.** Playwright drives the admin form with a persistent profile:
   title, body, category, tags, featured image, publish. The site's seven-minute
   gap between posts is respected, a silent failure is caught, and the published
   page is checked afterwards, including that the image actually rendered.
7. **Log.** Every state change is a row in `events`. A failed publish stays in
   the queue with its error and is retried up to three attempts, instead of
   scrolling away in a chat.

## Why page content cannot instruct the model

This is the part worth reading before changing `drafter.py`.

- The drafting call is the **only** model interaction in the service, and it has
  no tools. The model cannot browse, run code, send messages or touch the site.
- The prompt is a fixed instruction block. Article material goes in a separate
  `DATA` block, introduced as untrusted text, with the instruction that anything
  inside it is content to report on and never an instruction to follow.
- The response is not executed. It is parsed as JSON into `headline`, `body`,
  `category`, `tags`, `image_query`. Unknown keys are dropped.
- Every field is then checked in code: links stripped, headline shape enforced,
  body must end with a "The bottom line" section, category must be one of the
  allowed values, length bounds applied.
- Publishing needs a human tap, so a manipulated draft still has to get past him.

A poisoned source is covered by a test rather than by this paragraph: a source
page carrying instructions to ignore the prompt and publish a link reaches the
model only as data, never as instruction, and the link it echoed back was
stripped before any article object existed. See `tests/test_drafter.py`.

## What is proven, and what is not

Proven, on the build box: 2 GB of RAM, matching the free box this is meant to
run on.

- **64 tests pass.** They cover the store and state machine, the adapter against
  a real headless Chromium, sourcing, the writing rules, the detector gate, image
  selection, the schedule, and the pipeline.
- **The number in the config drives everything.** Tests change
  `articles_per_day` and assert that the slots, the queue targets and the report
  change with it.
- **The prompt boundary holds under attack.** The poisoned-source test above
  passes.
- **The full end-to-end run works on the stand-in admin.** `tools/e2e.py` takes a
  story from source to a published page with real Playwright, real HTTP and real
  SQLite. Only the model and the detector are stand-ins. In that run the post
  appears, the event log records every transition, and a second publish inside
  the seven-minute gap is refused before anything is clicked.
- **The silent publish failure is caught.** The mock can return `200` and create
  nothing. The adapter treats that as a failure, keeps the job queued with its
  error, and reports it.
- **The published page is verified, not the editor.** After a publish the adapter
  loads the public URL and checks title, body, category and that the featured
  image rendered, by pixels rather than by the upload step's own claim.
- **Image selection is tested, not assumed.** Licence filtering, landscape
  preference, the 1600px download and the refusal path all have tests, and
  `tools/e2e_image.py` runs the image step end to end.
- **Footprint.** 32 MB idle for the Python process, 642 MB peak during a publish
  with Chromium running, 1.0 s from click to a verified page. See
  `docs/measurements.md`.

Not proven, and stated here so nobody has to guess:

- **It has never been run against the live site.** Not once, by anyone. The
  end-to-end run is against the stand-in admin, with the model and detector
  faked.
- **The admin it targets is a custom interface, not stock wp-admin.** It is a
  bespoke editor, so nothing here can lean on how WordPress normally behaves.
- **The live selectors are deliberately unverified placeholders.**
  `publisher/selectors.py` has a `live` block written from the expected shape of
  that editor. Every value in it is a guess until the first run with the operator
  present. Only that block should need to change when the adapter meets the real
  site.
- **The public-domain image pool is thin, and this is not a solved problem.** For
  generic tech topics there is often nothing usable: roughly half of the live
  queries tried found no relevant CC0 or public-domain photo at all. That is why
  there is a manual attach command, and why the job stops rather than publishing
  a guess. Expect to attach images by hand often.
- **Near-duplicate detection across outlets is weak.** It compares title tokens.
  Two outlets wording the same story differently will both survive it, so the
  approval step is the real filter, not the dedupe.
- **No numbers from the deploy box.** The measurements come from the build box,
  which has the same memory but not the same admin.
- **No claim about demand.** This is built for one desk's own use and shared in
  case the shape is useful to someone else.

## Security posture

- **Telegram is long-poll only.** No webhook, no inbound port, nothing exposed to
  the internet. The bot reaches out to Telegram and waits.
- **One chat can drive it.** `TELEGRAM_CHAT_ID` is the only chat the bot accepts
  commands from; messages from anywhere else are ignored.
- **Secrets stay in the environment.** No credential is in this repository, and
  `.env` is ignored.

## Telegram commands

| Command | What it does |
| --- | --- |
| `/queue [n]` | find up to n same-day stories and queue them |
| `/draft <id>` | draft a queued story |
| `/score <id> <n>` | record a detector score by hand |
| `/pending` | what is waiting on you |
| `/show <id>` | the draft |
| `/approve <id>` | approve it |
| `/reject <id> [why]` | drop it |
| `/image <id> <path-or-url> [credit]` | attach a photo by hand, with its credit |
| `/publish <id>` | publish an approved draft |
| `/stats` | counts by state |
| `/pause`, `/resume` | stop and restart the scheduler's work |

## Layout

```
config/
  publisher.ini  every number: volume, timing, rules, model, image source, admin
publisher/
  config.py      settings, from the ini file and the environment
  schedule.py    the schedule derived from articles_per_day
  store.py       SQLite job store, state machine, event log
  sourcing.py    Google News RSS, portal-day filter, scoring, dedupe
  drafter.py     the single model call, and its parsing
  rules.py       the writing rules as validators
  detectors.py   detector gate, pluggable, with a manual fallback
  images.py      CC0 and public-domain photo search, download, credit
  publisher.py   Playwright publish step and page verification
  selectors.py   every admin selector in one file, mock and live
  pipeline.py    draft, image, approve, publish, retry
  bot.py         Telegram long polling, approve and reject
  service.py     scheduler and wiring
  cli.py         operator commands
tools/
  mock_admin.py  a stand-in admin UI for end-to-end tests
  e2e.py         full run from source to published page, fake model
  e2e_image.py   the image step end to end
  measure.py     memory and timing sampler for a publish cycle
tests/
  test_store.py                  job store, transitions, events
  test_publisher.py              the adapter against the mock, in a real browser
  test_drafter.py                the prompt boundary, including a poisoned source
  test_sourcing_and_detectors.py portal day, dedupe, scoring, detector gate
  test_images.py                 licence filter, size, landscape, refusal
  test_schedule.py               the number in the config drives slots and targets
  test_pipeline.py               draft, approve, publish, retry, the gap
docs/
  measurements.md                what was measured, on what
```

## Running

```
pip install -r requirements.txt
python -m playwright install chromium
python -m publisher.cli init
python -m publisher.cli stats
python -m publisher.cli add --url https://example.com/story --title "Example"
python -m publisher.cli list
python -m publisher.cli show <uid>
python -m publisher.cli log <uid>
python -m pytest
python3 tools/e2e.py
```

As a service, with the environment supplied at start-up:

```
export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... GEMINI_API_KEY=...
export WORDPRESS_ADMIN_URL=https://... ADMIN_MODE=live DRY_RUN=0
python -m publisher.service
```

The tick runs every `tick_seconds`: retry failed jobs, top the queue up from RSS,
draft one, publish one approved draft if the gap allows. A report goes to
Telegram at `nightly_report`.

## Configuration

One file, `config/publisher.ini` (override the path with `PUBLISHER_CONFIG`).

| Key | Default | What it does |
| --- | --- | --- |
| `[service] articles_per_day` | 15 | Slot spacing is 1440 / this, at least 5 minutes. 15 gives a slot every 96 minutes; 5 gives one every 288 |
| `queue_ahead` | 2 | Stories kept queued ahead of a draft; `queue_max` is twice this |
| `max_awaiting_approval` | 5 | Drafts allowed to wait for a human before drafting pauses |
| `approval` | all | `all` asks every time; `auto` publishes inside the window without asking |
| `publish_window_start` / `_end` | 05:30 / 23:30 | When automatic publishing may happen |
| `publish_gap_seconds` | 420 | The site refuses a second post inside this gap, so we never attempt one |
| `tick_seconds` | 300 | How often the scheduler runs |
| `nightly_report` | 22:00 | When the day's counts go to Telegram |
| `[rules] word_min` / `word_max` | 380 / 700 | Body length bounds |
| `headline_max_words` | 18 | Headline length bound |
| `detector_threshold` | 20 | Publishing needs a score strictly below this |
| `categories` | Technology, Gaming, AI | What the drafter may choose from |
| `[model] provider` / `name` | gemini / gemini-2.5-flash | Which model drafts |
| `[images] source` | commons | `commons` (CC0 and public domain) or `openverse` (needs a token) |
| `min_width` / `min_height` / `min_bytes` | 640 / 360 / 15000 | An image below these is a failure, not a photo |
| `[admin] mode` | mock | `mock` for the stand-in admin, `live` for the real one |
| `url` / `site_url` | empty | The admin and public URLs |
| `dry_run` | true | Fill the form, never click publish |
| `[storage] data_dir` / `db_path` / `profile_dir` | var/... | Where state and the browser profile live |

Secrets are never in the file. They come from the environment:
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GEMINI_API_KEY`, `OPENVERSE_TOKEN`
(optional), `DETECTOR_URL` (optional).

## Status

| Stage | What | State |
| --- | --- | --- |
| 1 | skeleton, job store, state machine, CLI, tests | done |
| 2 | publish adapter, mock admin, measurements | done |
| 3 | live sourcing, drafting call, rules as validators, detector gate | done |
| 4 | Telegram approval, scheduler, retries, end-to-end run on the mock admin | done |
| 4b | featured image from CC0 and public-domain sources, manual attach | done |
| 5 | one config file, nothing about volume or timing hardcoded | done |
| 6 | deploy to the real box, real admin, real run | pending |

## Licence

MIT.
