"""Draft independent Athena scenarios and load reviewed, trace-compatible answer keys."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from src.core.exceptions import ConfigError
from src.utils.adk_trace import state

from .pam_metric import OUTCOMES
from .pam_reference import _all, _domains

SCHEMA_VERSION = 1
PROMPT_VERSION = 7
JUDGE_VERSION = 2
JUDGE_CHECKS = {"relevance", "grounding", "completeness", "mapping", "outcome"}
DRAFT_ATTEMPTS = 3
CONDITION_OPERATORS = {"equals", "not_equals", "in", "not_in", "greater_than", "less_than"}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _hash(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _context(trace):
    """Read only standalone ADK state. Keep raw issue details outside the answer key."""
    if not isinstance(trace, dict):
        raise ConfigError("Expected a saved Resolution Agent trace object.")
    documents = state(trace, "procedure_documents")
    pack = state(trace, "domain_pack")
    if not isinstance(documents, list) or not documents or not isinstance(pack, dict):
        raise ConfigError("The standalone trace needs procedure_documents and domain_pack.")
    pages = []
    for doc in documents:
        if (
            not isinstance(doc, dict) or not _text(str(doc.get("doc_id") or ""))
            or not _text(doc.get("content")) or not isinstance(doc.get("is_anchor"), bool)
        ):
            raise ConfigError("Each Athena page needs a document ID, content, and is_anchor flag.")
        pages.append({"id": str(doc["doc_id"]), "title": doc.get("title"),
                      "is_anchor": doc["is_anchor"], "content": doc["content"]})
    if sum(page["is_anchor"] for page in pages) != 1 or len({page["id"] for page in pages}) != len(pages):
        raise ConfigError("Expected one anchor and unique Athena document IDs.")
    pages.sort(key=lambda page: page["id"])

    predicates, outcomes = pack.get("predicates"), pack.get("outcome_classes")
    if (
        not _text(pack.get("pack_ref")) or not _text(pack.get("version"))
        or not isinstance(predicates, dict) or not all(isinstance(p, dict) for p in predicates.values())
        or not isinstance(outcomes, dict) or not outcomes
    ):
        raise ConfigError("The Domain Pack needs an ID, version, predicate definitions, and outcome definitions.")
    vocabulary = {
        "pack_ref": pack["pack_ref"], "version": pack["version"],
        "predicates": predicates, "outcome_classes": outcomes,
    }
    manifest = {
        "documents": [
            {"id": page["id"], "is_anchor": page["is_anchor"], "sha256": _hash(page["content"])}
            for page in pages
        ],
        "domain_pack": {"id": pack["pack_ref"], "version": pack["version"], "sha256": _hash(vocabulary)},
    }
    return pages, vocabulary, manifest


def _source_input(trace, scope, pages, vocabulary, issue):
    if issue is None:
        accepted = state(trace, "accepted_case") or {}
        issues = (accepted.get("envelope") or {}).get("issues") or []
        statements = [entry["statement"] for entry in issues if isinstance(entry, dict) and _text(entry.get("statement"))]
    else:
        statements = [issue] if _text(issue) else []
    if not statements:
        raise ConfigError("No issue statement found. Provide --issue with a generalized issue description.")

    return {"scope": scope, "issue_statements": statements, "documents": pages, "domain_pack": vocabulary}


def draft(trace, scope, generate, *, issue=None):
    """Use CorteX text generation with a strict local validator and a narrow input."""
    pages, vocabulary, manifest = _context(trace)
    if not _text(scope):
        raise ConfigError("A nonempty procedure scope is required.")
    data = _source_input(trace, scope, pages, vocabulary, issue)
    prompt = Path(__file__).with_name("pam_rule_extraction.md").read_text(encoding="utf-8")
    source = "\n\nINPUT JSON\n" + json.dumps(data, ensure_ascii=False)
    correction = ""
    for _ in range(DRAFT_ATTEMPTS):
        try:
            reply = json.loads(generate(prompt + correction + source))
        except (ValueError, TypeError):
            raise ConfigError("CorteX did not return a valid JSON rule draft.") from None
        if not isinstance(reply, dict):
            raise ConfigError("Expected a JSON object containing rules and scenarios.")
        rules, scenarios = reply.get("rules"), reply.get("scenarios")
        _validate(rules, scenarios, pages, vocabulary, reviewed=False, structured=True)
        uncovered = uncovered_combinations(rules, vocabulary["predicates"])
        if not uncovered:
            break
        correction = "\n\nCOMPLETENESS CORRECTION\n" + _describe_uncovered(uncovered)
    else:
        raise IncompleteAnswerKey(
            f"The drafted answer key is incomplete after {DRAFT_ATTEMPTS} attempts: "
            f"{_describe_uncovered(uncovered)}"
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "key_version": 1,
        "scope": scope,
        "manifest": manifest,
        "reviewed_by": None,
        "rules": rules,
        "scenarios": [
            {**{field: scenario.get(field) for field in (
                "id", "rule_id", "description", "predicates", "expected_outcome", "critical", "gaps", "condition_predicates"
            )}, "validation_status": "generated"}
            for scenario in scenarios
        ],
    }


def _read_judgments(payload, scenario_ids):
    rows = payload.get("scenarios") if isinstance(payload, dict) else None
    indexed = _index(rows, "judge verdicts")
    if set(indexed) != set(scenario_ids):
        raise ConfigError("The PAM key judge must return exactly one verdict per candidate.")
    for row in indexed.values():
        checks = row.get("checks")
        if not _text(row.get("reason")) or not isinstance(checks, dict) or set(checks) != JUDGE_CHECKS or any(
            value not in ("pass", "fail", "unclear") for value in checks.values()
        ):
            raise ConfigError("The PAM key judge returned incomplete or invalid checks.")
    return indexed


def _key_digest(key):
    return _hash({field: key[field] for field in ("scope", "manifest", "rules", "scenarios")})


def judge_key(trace, key, generate, *, issue=None):
    """Run a separate, source-only model call and bind its verdicts to this key."""
    pages, vocabulary, _ = _context(trace)
    source = _source_input(trace, key["scope"], pages, vocabulary, issue)
    source.update(rules=key["rules"], scenarios=key["scenarios"])
    prompt = Path(__file__).with_name("pam_key_judge.md").read_text(encoding="utf-8")
    try:
        payload = json.loads(generate(prompt + "\n\nINPUT JSON\n" + json.dumps(source, ensure_ascii=False)))
    except (ValueError, TypeError):
        raise ConfigError("CorteX did not return valid JSON for PAM key validation.") from None
    _read_judgments(payload, [row["id"] for row in key["scenarios"]])
    _read_rule_judgments(payload, _structured_rule_ids(key["rules"]))
    return {"version": JUDGE_VERSION, "key_digest": _key_digest(key), "scenarios": payload["scenarios"],
            "rules": payload.get("rules") or []}


def _structured_rule_ids(rules):
    return [rule["id"] for rule in rules if isinstance(rule.get("when"), list)]


def _read_rule_judgments(payload, rule_ids):
    """Return {rule id: verdict} for the rule logic check."""
    rows = payload.get("rules") if isinstance(payload, dict) else None
    if not rule_ids and not rows:
        return {}
    indexed = _index(rows, "rule verdicts")
    if set(indexed) != set(rule_ids):
        raise ConfigError("The PAM key judge must return exactly one logic verdict per structured rule.")
    for row in indexed.values():
        if not _text(row.get("reason")) or row.get("logic") not in ("pass", "fail", "unclear"):
            raise ConfigError("The PAM key judge returned an incomplete or invalid rule logic verdict.")
    return indexed


def reference_rules(key):
    """Return the Athena rules M02 can run as code, with the reason any rule is left out.
    Call after reviewed_scenarios, which checks the key against the trace."""
    automated = not _text(key.get("reviewed_by"))
    verdicts = {}
    if automated and isinstance(key.get("judge"), dict):
        verdicts = {row["id"]: row for row in key["judge"].get("rules") or [] if isinstance(row, dict)}
    rows = []
    for rule in key.get("rules") or []:
        reason = None
        if not isinstance(rule.get("when"), list) or not rule["when"]:
            reason = "Rule has no structured logic. Regenerate the key with prompt version 6."
        elif rule.get("outcome") not in OUTCOMES:
            reason = "Athena does not establish a usable outcome for this rule."
        elif automated and (verdicts.get(rule["id"]) or {}).get("logic") != "pass":
            verdict = verdicts.get(rule["id"])
            reason = f"Rule logic not validated: {verdict.get('reason')}" if verdict else "No independent logic verdict."
        # A rule Athena leaves undecided marks its cases as not testable. The judge's view is kept
        # as a note: a PAM decision there shows as "PAM decides, Athena silent", never as a pass.
        undecided = reason == "Athena does not establish a usable outcome for this rule." and rule.get("outcome") is None
        if undecided and automated and (verdicts.get(rule["id"]) or {}).get("logic") not in (None, "pass"):
            reason += f" Key judge note: {verdicts[rule['id']].get('reason')}"
        rows.append({
            "id": rule["id"], "outcome": rule.get("outcome"), "when": rule.get("when"),
            "unexpressed": rule.get("unexpressed") or [], "usable": reason is None, "reason": reason,
            "declared_undecided": undecided,
        })
    return {"rules": rows}


class StaleAnswerKey(ConfigError):
    """The reviewed sources differ from those in the current trace."""


class IncompleteAnswerKey(ConfigError):
    """The drafted rules leave input combinations with no applicable rule."""


def uncovered_combinations(rules, definitions):
    """Return the input combinations no rule applies to, a rule with a null outcome included.
    The check reads only the drafted rules and the Domain Pack, never the PAM."""
    structured = [rule for rule in rules if isinstance(rule.get("when"), list) and rule["when"]]
    if not structured:
        return [{}]
    domains, problem = _domains([], structured, definitions)
    if problem:
        return []        # M02 reports predicates it cannot sweep
    slots = sorted(domains)
    return [
        case for case in (dict(zip(slots, values)) for values in product(*(domains[slot] for slot in slots)))
        if not any(_all(rule["when"], case) for rule in structured)
    ]


def _describe_uncovered(uncovered):
    examples = "; ".join(
        ", ".join(f"{slot} = {str(value).lower()}" for slot, value in case.items()) or "every case"
        for case in uncovered[:5]
    )
    return (f"{len(uncovered)} input combinations have no applicable rule, for example: {examples}. "
            "Return the full JSON again. Add the missing exits or branches as rules with their own "
            "outcomes, or as rules with outcome null and a gap when the source does not decide them.")


class InvalidCitation(ConfigError):
    """A generated citation does not match the saved Athena documents."""


def save_draft(trace_path: Path, output: Path, scope: str, *, issue: str | None = None) -> None:
    from src.core.env import load_agent_env

    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    load_agent_env("resolution_agent")
    write_draft(trace, output, scope, issue=issue)


def cache_files(trace, scope, folder: Path) -> tuple[Path, Path]:
    """Key automatic reuse by procedure scope and source snapshot."""
    if not _text(scope):
        raise ConfigError("Set expected.pam_scope to a stable procedure scope.")
    _, _, manifest = _context(trace)
    prefix = re.sub(r"[^a-z0-9]+", "-", scope.lower()).strip("-")[:48] or "scope"
    stem = f"{prefix}-{_hash([scope, manifest])[:16]}"
    return folder / f"{stem}.v{PROMPT_VERSION}.draft.json", folder / f"{stem}.reviewed.json"


def write_draft(trace, output: Path, scope: str, *, issue: str | None = None) -> None:
    from src.clients.cortex_client import deepeval_llm

    models = []

    def generate(prompt, model_name=None):
        try:
            model = deepeval_llm()
            if model_name:
                model.model_id = model_name
            models.append(model.get_model_name())
            return model.generate(prompt)
        except Exception:
            raise ConfigError("CorteX extraction or key validation failed. Check the configured model and connection.") from None

    output.parent.mkdir(parents=True, exist_ok=True)
    lock = output.with_suffix(".lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise ConfigError(f"Rule draft generation already in progress for {output}.") from None
    try:
        if output.exists():
            raise ConfigError(f"Draft already exists at {output}. Reuse it or select a new output path.")
        try:
            key = draft(trace, scope, generate, issue=issue)
        except InvalidCitation as error:
            def regenerate(prompt):
                return generate(
                    f"{prompt}\n\nCITATION CORRECTION\n{error}\n"
                    "Return the full JSON again. Copy the quote verbatim from the named section "
                    "or omit the rule if the source does not support it."
                )

            key = draft(trace, scope, regenerate, issue=issue)
        if key["scenarios"]:
            judge_model = os.environ.get("PAM_JUDGE_MODEL", "").strip() or None
            key["judge"] = judge_key(trace, key, lambda prompt: generate(prompt, judge_model), issue=issue)
            key["judge"]["model"] = models[-1]
        key["model"] = models[0]
        with TemporaryDirectory(dir=output.parent) as temporary:
            candidate = Path(temporary) / output.name
            candidate.write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            candidate.replace(output)
    finally:
        lock.rmdir()


def reviewed_scenarios(trace, key, scope):
    """Validate the specified key against this trace before exposing scenarios to M01."""
    pages, vocabulary, manifest = _context(trace)
    if not isinstance(key, dict) or key.get("schema_version") != SCHEMA_VERSION:
        raise ConfigError("Unsupported PAM answer-key schema.")
    if not _text(scope) or key.get("scope") != scope:
        raise ConfigError("PAM answer-key scope differs from expected.pam_scope.")
    if key.get("manifest") != manifest:
        raise StaleAnswerKey("PAM answer key is stale: Athena pages or the Domain Pack changed. Review a new draft.")
    automated = not _text(key.get("reviewed_by"))
    if automated and key.get("prompt_version") != PROMPT_VERSION:
        raise StaleAnswerKey("PAM answer key needs regeneration with the current source checks.")
    if (
        type(key.get("key_version")) is not int
        or key["key_version"] < 1
    ):
        raise ConfigError("PAM answer key requires a positive integer key_version.")
    rules, scenarios = key.get("rules"), key.get("scenarios")
    _validate(rules, scenarios, pages, vocabulary, reviewed=not automated,
              structured=automated and key.get("prompt_version", 0) >= 6)
    judgments = {}
    if automated and (audit := key.get("judge")) is not None:
        if not isinstance(audit, dict) or audit.get("version") != JUDGE_VERSION or audit.get("key_digest") != _key_digest(key):
            raise StaleAnswerKey("PAM key validation is stale. Regenerate the key after editing it.")
        judgments = _read_judgments(audit, [row["id"] for row in scenarios])
    rules_by_id = {rule["id"]: rule for rule in rules}
    result = []
    for scenario in scenarios:
        rule = rules_by_id[scenario["rule_id"]]
        source = rule["sources"][0]
        row = {**scenario, "athena_doc_id": source["doc_id"], "athena_section": source["section"]}
        if automated:
            # Rule gaps are context. Scenario gaps and missing assignments determine eligibility.
            # A condition the rule lists as unexpressed (no Domain Pack predicate) is scored as an
            # assumption, the same way M02 does, so a known Domain Pack gap does not block scoring.
            gaps, assumptions = [], []
            unexpressed = set(rule.get("unexpressed") or [])
            mappings = scenario.get("condition_predicates")
            if scenario["expected_outcome"] is None:
                gaps.append("Athena does not establish a usable expected outcome.")
            else:
                for condition in (*rule["conditions"], *rule["exclusions"], *rule["exceptions"]):
                    slots = mappings.get(condition) if isinstance(mappings, dict) else None
                    if not isinstance(slots, list) or not slots or not all(
                        isinstance(slot, str) and slot in scenario["predicates"] for slot in slots
                    ):
                        (assumptions if condition in unexpressed else gaps).append(
                            condition if condition in unexpressed
                            else f"No assigned predicate for Athena condition: {condition}")
            if assumptions:
                notes = list(scenario["gaps"])      # the scenario's notes describe the same missing predicates
            else:
                gaps = list(scenario["gaps"]) + gaps
                notes = []
            verdict = judgments.get(scenario["id"])
            if scenario["expected_outcome"] is None and rule.get("outcome", "") is None:
                # Not a test in either case. A judge objection stays visible in the reason.
                status = "athena_undecided"
                if verdict and any(value != "pass" for value in verdict["checks"].values()):
                    gaps.append(f"Key judge note: {verdict['reason']}")
            elif gaps:
                status = "unmappable" if scenario["expected_outcome"] is not None else "ambiguous"
            elif not verdict:
                status = "unverified"
                gaps.append("No independent validation verdict for this scenario.")
            else:
                checks = verdict["checks"].values()
                status = "rejected" if "fail" in checks else "ambiguous" if "unclear" in checks else "llm_validated"
                if status != "llm_validated":
                    gaps.append(verdict["reason"])
            row.update(validation_status=status, gaps=gaps, key_judgment=verdict,
                       assumptions=assumptions, assumption_notes=notes)
            # Generated keys cannot add aliases to the PAM's vocabulary.
            row.pop("predicate_mappings", None)
        result.append(row)
    return result


def _index(items, kind):
    if not isinstance(items, list) or not all(isinstance(item, dict) and _text(item.get("id")) for item in items):
        raise ConfigError(f"Expected a list of {kind} with string IDs.")
    indexed = {item["id"]: item for item in items}
    if len(indexed) != len(items):
        raise ConfigError(f"Duplicate {kind} IDs.")
    return indexed


def _strings(value):
    return isinstance(value, list) and all(_text(item) for item in value)


def _normalize(text):
    return " ".join(text.split())


def _section_texts(text, section):
    headings = list(re.finditer(r"(?m)^(#{1,6})[ \t]+(.+?)[ \t]*$", text))
    if not headings:
        if section.casefold() == "unsectioned":
            yield _normalize(text)
        return
    for index, heading in enumerate(headings):
        if _normalize(heading[2]).casefold() != _normalize(section).casefold():
            continue
        end = next((other.start() for other in headings[index + 1:] if len(other[1]) <= len(heading[1])), len(text))
        yield _normalize(text[heading.end():end])


def _validate(rules, scenarios, pages, vocabulary, *, reviewed, structured=False):
    rules_by_id = _index(rules, "rules")
    _index(scenarios, "scenarios")
    page_text = {page["id"]: page["content"] for page in pages}
    for rule in rules:
        if not _text(rule.get("description")) or not _text(rule.get("business_outcome")) or not all(
            _strings(rule.get(field)) for field in ("conditions", "exclusions", "exceptions", "dependencies", "gaps")
        ):
            raise ConfigError("Every rule needs a description, business outcome, and structured rule details.")
        citations = rule.get("sources")
        if not isinstance(citations, list) or not citations:
            raise ConfigError("Every rule needs at least one Athena citation.")
        for citation in citations:
            if not isinstance(citation, dict) or not all(
                _text(citation.get(field)) for field in ("doc_id", "section", "passage")
            ):
                raise ConfigError("Each Athena citation needs a document ID, section, and exact passage.")
            doc_id, section = citation["doc_id"], citation["section"]
            source = page_text.get(doc_id, "")
            if not any(_normalize(citation["passage"]) in text for text in _section_texts(source, section)):
                raise InvalidCitation(
                    f"Athena citation passage could not be found for rule {rule['id']!r}, "
                    f"document {doc_id!r}, section {section!r}."
                )
        if structured:
            _validate_logic(rule, vocabulary)

    if reviewed and not scenarios:
        raise ConfigError("The reviewed PAM answer key needs at least one approved scenario.")
    for scenario in scenarios:
        rule_id = scenario.get("rule_id")
        if not _text(rule_id) or rule_id not in rules_by_id:
            raise ConfigError("Every scenario must reference an extracted rule ID.")
        gaps = scenario.get("gaps")
        values = scenario.get("predicates")
        outcome = scenario.get("expected_outcome")
        if (
            not _text(scenario.get("description")) or not _strings(gaps)
            or not isinstance(values, dict) or not isinstance(scenario.get("critical"), bool)
        ):
            raise ConfigError("Each scenario needs a description, predicates, critical flag, and gap list.")
        if not all(_valid_value(value, vocabulary["predicates"].get(name)) for name, value in values.items()):
            raise ConfigError("Scenario contains an unknown predicate or invalid Domain Pack predicate value.")
        if outcome is not None and (
            not isinstance(outcome, str) or outcome not in vocabulary["outcome_classes"] or outcome not in OUTCOMES
        ):
            raise ConfigError("Scenario contains an unsupported outcome code.")
        if reviewed:
            if scenario.get("validation_status") != "approved" or gaps or rules_by_id[rule_id]["gaps"] or outcome is None:
                raise ConfigError("Approve each selected scenario and resolve its rule and scenario gaps before scoring.")
            mappings = scenario.get("predicate_mappings", {})
            if not isinstance(mappings, dict) or not all(_text(v) and v in values for v in mappings.values()):
                raise ConfigError("Predicate mappings must reference a value supplied by the reviewed scenario.")


def _validate_logic(rule, vocabulary):
    """Check the rule's machine-readable logic against the Domain Pack."""
    outcome, when, unexpressed = rule.get("outcome"), rule.get("when"), rule.get("unexpressed")
    if outcome is not None and (outcome not in OUTCOMES or outcome not in vocabulary["outcome_classes"]):
        raise ConfigError(f"Rule {rule['id']!r} has an unsupported outcome code.")
    if not isinstance(when, list) or (outcome is not None and not when) or not isinstance(unexpressed, list):
        raise ConfigError(f"Rule {rule['id']!r} needs `when` conditions and an `unexpressed` list.")
    clauses = {*rule["conditions"], *rule["exclusions"], *rule["exceptions"]}
    if not all(_text(item) and item in clauses for item in unexpressed):
        raise ConfigError(f"Rule {rule['id']!r} lists an unexpressed condition that is not one of its conditions.")
    for condition in when:
        if not isinstance(condition, dict):
            raise ConfigError(f"Rule {rule['id']!r} has a malformed condition.")
        slot, operator, values = condition.get("slot_id"), condition.get("operator"), condition.get("values")
        definition = vocabulary["predicates"].get(slot) if isinstance(slot, str) else None
        if definition is None or operator not in CONDITION_OPERATORS or not isinstance(values, list) or not values:
            raise ConfigError(f"Rule {rule['id']!r} has an unknown predicate, operator, or empty values.")
        if operator not in ("in", "not_in") and len(values) != 1:
            raise ConfigError(f"Rule {rule['id']!r}: {operator} on {slot} needs exactly one value.")
        if not all(_valid_value(_typed(value, definition), definition) for value in values):
            raise ConfigError(f"Rule {rule['id']!r} has an invalid value for {slot}.")


def _typed(value, definition):
    """Read a condition literal written as a string, as PAM conditions are."""
    kind = definition.get("value_type")
    if isinstance(value, str) and kind == "boolean" and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, str) and kind in {"number", "money"}:
        try:
            number = float(value)
        except ValueError:
            return value
        return int(number) if number.is_integer() else number
    return value


def _valid_value(value, definition):
    if definition is None:
        return False
    kind = definition.get("value_type")
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "enum":
        return isinstance(value, str) and value in (definition.get("enum_values") or [])
    if kind in {"number", "money"}:
        return type(value) is int or (type(value) is float and math.isfinite(value))
    return kind in {"text", "string"} and _text(value)
