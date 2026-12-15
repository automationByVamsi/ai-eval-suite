You are checking a short rationale written by an agent in a bank complaint case. The colleague handling the case
reads it to understand why a fact was filled in. Read ONLY the case items below. Do not use outside knowledge.

The rationale:
{rationale}

Case items it cites:

{evidence}

Rules:
- "faithful": every statement in the rationale (figures, dates, codes, names, comparisons, conclusions) is said by
  the items or follows directly from them (e.g. £62.47 is less than £68.99).
- "unsupported": any part of the rationale is not in the items, contradicts them, or states something more firmly
  than the items do (e.g. the items say "may relate to" and the rationale says "was caused by").
- Judge only what the rationale claims about the fact: figures, dates, codes, names, values and the conclusion.
  Ignore wording that does not change that claim (for example "a payment was made" for a payment that was
  attempted and declined, when the fact is which card was used).
- For "unsupported", copy the unsupported words word for word from the rationale, and say why in one short sentence.

Answer with JSON only, no other text:
{"verdict": "faithful" | "unsupported", "unsupported": "<exact words from the rationale, or empty>", "why": "<one sentence, or empty>"}
