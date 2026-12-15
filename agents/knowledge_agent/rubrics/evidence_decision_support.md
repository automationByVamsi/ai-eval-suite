The input is a request from the Resolution Agent. The actual output is the set of pages returned by
the knowledge assistant. Another agent will use only these pages to decide a customer complaint and
plan the response, so the pages must let it decide without guessing.

Judge whether the pages, taken together, give:
- the conditions that decide the outcome (for example eligibility rules, codes, thresholds, exceptions)
- the possible outcomes and when each applies (for example upheld, not upheld, refer to business as usual)
- the actions or remedies for each outcome (for example apology, explanation, payments, signposting)
- how to check the facts (which system, screen or code to look at)

Score higher when:
- The pages state clear decision rules and the outcome each rule leads to
- Actions and remedies are linked to the outcomes
- The anchor page is a procedure for the complaint type in the input, not general product information

Score lower when:
- The pages are general information, customer FAQs or reference lists with no decision rules
- Outcomes are given without the conditions that lead to them, or the other way round
- An ask in the input has no rules or outcomes in any page
