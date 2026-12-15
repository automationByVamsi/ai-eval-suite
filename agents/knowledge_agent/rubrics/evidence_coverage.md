The input is a request from the Resolution Agent for the bank's procedure pages. It can hold more
than one ask (for example: how to investigate a declined debit card payment, AND how to handle a
complaint raised by a third party). The actual output is the set of pages the knowledge assistant
returned, each with its title and text.

Step 1: list each distinct ask in the input.
Step 2: for each ask, decide whether at least one returned page gives specific guidance on it
(steps, rules or conditions), not just a passing mention or a one-line redirect to another team.
Score by the share of asks that are covered.

Score higher when:
- Every ask in the input has at least one page with specific guidance on it
- The pages for each ask are about the same product, channel and situation as the ask

Score lower when:
- An ask has no page at all, or only a passing mention or redirect
- Most pages cover one ask and the other ask is left out
- Pages are about a different product or situation than the ask
