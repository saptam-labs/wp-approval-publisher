# Measurements

Machine: the build box, 2 GB RAM, which matches the free Uppcoder Spark box the
service is meant to run on.

## Publish cycle, mock admin, headless Chromium

Measured with `python3 tools/measure.py` on 28 December 2026. The script samples
the resident memory of the whole process tree (the Python process plus every
Chromium process it starts) every 200 ms.

| What | Value |
| --- | --- |
| Python process, idle, before the browser starts | 32 MB |
| Peak during a publish (Python plus Chromium) | 642 MB |
| Publish cycle, click to published page | 1.0 s |
| Verification of the public page | ok |

Headroom on a 2 GB box after a publish: about 1.35 GB. That is where the
drafting call and the Telegram polling live, and it is the reason this service
fits where OpenClaw does not: OpenClaw alone measured 1,253 to 1,345 MiB in
conversation before a browser opens (playnhost, 17 Dec 2026).

## Still to measure on the real box

- The same numbers on Uppcoder Spark, with the real admin at deploy time.
- Memory with the scheduler and bot running between publishes.
