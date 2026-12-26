# Quality gates

Every published item must pass all applicable gates.

## 1. Beijing-date gate

- Store publication timestamp and event timestamp separately.
- Convert timestamps to `Asia/Shanghai` before deciding the daily window.
- A previous-day digest may not include a Beijing-next-day publication merely because the event happened on the publisher's local previous day. Keep it for the next digest.
- Record the exact last verified cutoff so repeated runs do not duplicate or skip events.

## 2. Canonical-source gate

- Use the issuing authority's notice, regulator page, company release, or publisher article as the source URL.
- Aggregator and Google News URLs are discovery links, not canonical originals.
- A generic index page is not an original document when an exact notice/PDF exists.
- If a primary document cannot be read, retain its exact canonical URL, cross-check operative details, and disclose the access limitation.

## 3. Evidence gate

- Prefer primary sources. Material media-only claims need two independent reliable sources or a clear `尚未官方确认` label.
- Social posts and anonymous claims stay in the observation queue.
- Separate confirmed fact, reasoned implication, and unverified lead.
- Do not call a memorandum, proposal, speech, or early project announcement an implemented policy or available order.

For indirect stories such as a flood, landslide, or epidemic, write and check three separate sentences before publication:

1. **Confirmed event:** what happened, where, when, and which original or corroborating source establishes it.
2. **Possible trade connection:** the specific demand, supply, transport, or procurement channel that could change, labeled `可能` until supported by evidence.
3. **Unconfirmed outcome:** explicitly say `尚无采购或订单证据` when the item mentions possible goods demand but no buyer, tender, order, or shipment has been verified.

If the second sentence cannot name a plausible cross-border goods channel, keep the event out of the digest. A proposed policy, consultation, or investigation must likewise state that it has not yet taken effect when that is true.

## 4. Cross-border goods trade connection gate

The item must answer: **How could this affect cross-border goods trade through demand, supply, rules, cost, payment, logistics, procurement, or sales channels?**

- Do not reject a relevant story because it concerns another country's exporters or a market outside the legacy tiers.
- A disaster or social change may have an indirect trade connection even without a confirmed order. Clearly label the connection as a possibility.
- Total trade growth or a domestic policy does not by itself prove product demand or a business opportunity.
- Leave profitability, customer targeting, and action decisions to the user.

## 5. Scope and causal gate

- Verify whether the event is national or local, temporary or permanent, announced or enforced, and which population or channel is affected.
- Mention only product families supported by the facts or a clearly labeled inference. Do not manufacture an order or commercial angle to fill a digest.

## 6. Compliance gate

- For sanctions, dual-use goods, war zones, payments, and re-export, identify concrete prohibited-goods, counterparty, end-use, routing, or settlement risks.
- Explain recognition and lawful handling; never provide evasion instructions.

## 7. Final project-manager review

Before delivery:

1. re-fetch every retained canonical source, using non-UI retrieval when possible and browser UI only when required;
2. check title, date, geography, operative facts, and canonical URL;
3. apply the cross-border goods trade connection gate;
4. deduplicate and compare against the prior event ledger;
5. downgrade or reject weak candidates;
6. validate the saved artifact and count retained/rejected items;
7. keep coverage gaps and technical counts in project state; tell the reader only the short, material coverage limitation.

Before publication, explain unfamiliar abbreviations, trade terms, and products at first mention in plain Chinese. State whether a measure is in force, under investigation, proposed, or only a possible consequence.

The review must also satisfy `retrieval-budget.md`: report funnel counts and browser usage, reuse cached checks, and stop at the current run limits rather than expanding the search indefinitely.

Use a controlled category vocabulary from `user-contract.md`; do not allow dozens of near-duplicate category names or mixed authority labels.
