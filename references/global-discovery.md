# Global daily discovery

Use this for every daily digest. The old incremental subscriptions are one input, not the coverage boundary.

## Search breadth before depth

Run a metadata pass across these eight region groups: North America; Latin America and Caribbean; Europe; Middle East; Central and South Asia; East and Southeast Asia; Africa; Oceania. Search in English plus an appropriate local language where it improves discovery. Cover both direct trade changes (customs, tariffs, product rules, ports, freight, payments, procurement) and indirect signals (disasters, supply interruptions, demand shifts). Rotate deeper searches toward regions with credible new leads; do not treat these groups as an exhaustive country list.

Use `scripts/global_discovery_queries.py YYYY-MM-DD` to prepare a balanced starting set of queries for the reporting day. The script generates prompts, **not search results or proof of coverage**. Run the searches through available non-UI tools in batches, then check relevant official, local-language and authoritative publisher pages. Add targeted queries for countries or events surfaced by the first pass.

Do not close discovery after reading the old six feeds or one carrier's news index. Before the digest is final, record for each region whether a metadata pass was attempted, whether any candidate survived triage, and the concrete access/date gaps. If one publisher dominates the retained items, review the other regions and news categories again; do not add weak items merely to diversify.

## Date and evidence triage

- Search snippets, crawl dates, URL path dates and future effective dates are **not** publication dates. Verify the exact source page or original notice. Convert a timestamp to Beijing time when present; mark date-only originals as local-date uncertainty.
- Keep an indirect event only when the event itself is confirmed and a specific cross-border goods channel can plausibly change. Mark possible demand as possible; no tender or order is claimed without evidence.
- Use aggregator pages only to locate an original. If the original is inaccessible, record the gap and do not convert an unsupported snippet into a verified headline.
- De-duplicate by underlying event, including a notice that a carrier or regulator republishes in an index.

The daily coverage ledger belongs in `06_运行状态`, with one row per region and a short source/category summary. A region with no verified story is `checked_no_qualifying_result` only if its metadata pass actually ran; otherwise it is `not_checked` or `access_gap`. Never call either state complete global coverage.
