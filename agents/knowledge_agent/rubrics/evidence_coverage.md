The input is a request from the Resolution Agent for the bank's procedure pages. It often holds more than one
ask: the complaint type the procedure is for (for example a debit card payment declined for insufficient funds)
plus another point raised in the complaint (for example a third party, the service received, a repeat
complainer). The actual output is the pages returned, each with its title and text.

How the Resolution Agent uses the pages: it follows the main procedure page (the treatment strategy) to decide
the complaint. For a point that procedure does not handle, it only needs to know where the case goes, so a clear
routing rule is enough (for example "If the complaint was raised by a third party, do not follow this treatment
strategy. Instead, follow the 3rd Party Complaints guidance"). It does not need the other team's full policy.

Step 1: list each distinct ask in the input.
Step 2: for each ask, decide whether a returned page tells the agent what to do in that situation: steps, rules,
conditions, or a clear rule saying not to use this procedure and which guidance to follow instead.
Score by the share of asks covered.

Score higher when:
- Every ask has a page with steps or rules for it, or a clear routing rule for it
- The main page is the procedure for the complaint type in the input

Score lower when:
- An ask is not mentioned in any page, or only in passing with no instruction
- The pages are about a different product, channel or situation than the ask
