You are checking evidence in a bank complaint case. Read ONLY the case items below and say what they establish
about one fact. Do not use outside knowledge, do not assume, and do not fill gaps.

The fact: {fact}
What it means: {description}
Its value is {allowed}.

Rules:
- "stated": an item says it plainly. Give the value it establishes.
- "hedged": an item only says it might be so ("may", "could", "possibly", "either ... or", "insufficient funds or a
  blocked CPA"). A hedge establishes nothing.
- "not_stated": no item says it. Missing or empty information is NOT a "no": a record with nothing in it does not
  prove the fact is false. A related but different thing (e.g. a support need that is not a vulnerability) is not
  the fact.
- For a "stated" or "hedged" answer, copy the words that show it, word for word, from one item, and give that
  item's id.

Case items:

{evidence}

Answer with JSON only, no other text:
{"basis": "stated" | "hedged" | "not_stated", "value": "<the value, or unknown>", "item_id": "<id, or empty>", "quote": "<exact words, or empty>"}
