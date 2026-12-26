# Retrieval funnel and operating budget

Use this policy for every live news scan. The goal is genuine source verification without uncontrolled browsing, repeated retrieval, or excessive context use.

## Three-stage funnel

1. **Batch discovery:** use search results, RSS, feeds, APIs, or other non-UI retrieval to collect only title, timestamp, publisher, short snippet, and candidate URL. Do not open a browser tab for each result.
2. **Metadata triage:** reject candidates that fail the date, scope, category, duplicate, or cross-border goods trade connection checks. Resolve aggregator links to canonical URLs where possible.
3. **Final verification:** retrieve the exact primary source only for finalists. Confirm the operative facts, date, geography, status, and causal link before publication.

Discovery proves that a candidate exists; final verification proves that it may be published. Do not replace final verification with a search snippet.

## Broad daily discovery

Keep discovery batched and bounded by the reporting window and available verification time:

- sample sources across world regions and useful local languages, then deepen where new relevant events appear;
- verify every retained item at its original source; do not impose a news count to fill or truncate the digest;
- use task-owned browser tabs only when non-UI retrieval fails, and never touch pre-existing user tabs;
- stop when the previous Beijing day is adequately scanned for the current run, then record uncovered markets or categories as coverage gaps.

Do not send individual urgent alerts; fold all verified events into the next morning digest.

## Browser discipline

- Prefer direct HTTP/search/feed retrieval. Browser UI is a fallback for pages that require rendering or interaction.
- Use a separate task-owned browser session. Record every created tab ID before interacting with it.
- Keep only the pages required for current finalists. Close only recorded task-created tabs.
- Never use the user's existing browsing session as working storage.

## Context and token discipline

- Extract only the fields needed by the event ledger and a short evidence note; do not copy full articles into context or files.
- Reuse structured candidate records between stages instead of re-summarizing the same page.
- Do not repeatedly load unchanged source inventories, prior briefs, or full ledgers. Read the last cutoff, hashes, and relevant rows first.
- When a page is long, locate the operative section and retain a short paraphrase plus the canonical URL.

## Cache and checkpoints

Maintain in `06_运行状态`:

- canonical URL and normalized event fingerprint;
- first-seen and last-checked timestamps;
- publication and event times in Beijing time;
- verification status and rejection reason;
- content hash or material-update marker when available;
- last successfully verified cutoff.

Skip unchanged URLs and event fingerprints. Re-open an earlier event only when the source changed materially or a new authoritative update appeared.

## Stop condition and reporting

Stop the run when the reporting window is exhausted or remaining candidates cannot pass a gate without disproportionate retrieval. Save the checkpoint and record internally:

- candidates discovered, shortlisted, verified, retained, and rejected;
- browser pages used;
- main rejection reasons;
- coverage gaps and the exact cutoff.

Partial but verified coverage is preferable to slow, expensive, unbounded browsing.
