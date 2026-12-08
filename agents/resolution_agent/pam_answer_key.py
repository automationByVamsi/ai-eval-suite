"""Draft independent Athena scenarios and load reviewed, trace-compatible answer keys."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from src.core.exceptions import ConfigError
from src.utils.adk_trace import state

from .pam_metric import OUTCOMES

SCHEMA_VERSION = 1
PROMPT_VERSION = 5
JUDGE_VERSION = 1
JUDGE_CHECKS = {"relevance", "grounding", "completeness", "mapping", "outcome"}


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
    try:
        reply = json.loads(generate(prompt + "\n\nINPUT JSON\n" + json.dumps(data, ensure_ascii=False)))
    except (ValueError, TypeError):
        raise ConfigError("CorteX did not return a valid JSON rule draft.") from None
    if not isinstance(reply, dict):
        raise ConfigError("Expected a JSON object containing rules and scenarios.")

    rules, scenarios = reply.get("rules"), reply.get("scenarios")
    _validate(rules, scenarios, pages, vocabulary, reviewed=False)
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
    return {"version": JUDGE_VERSION, "key_digest": _key_digest(key), "scenarios": payload["scenarios"]}


class StaleAnswerKey(ConfigError):
    """The reviewed sources differ from those in the current trace."""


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

    def generate(prompt):
        try:
            model = deepeval_llm()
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
            key["judge"] = judge_key(trace, key, generate, issue=issue)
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
    _validate(rules, scenarios, pages, vocabulary, reviewed=not automated)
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
            gaps = list(scenario["gaps"])
            mappings = scenario.get("condition_predicates")
            if scenario["expected_outcome"] is None:
                gaps.append("Athena does not establish a usable expected outcome.")
            else:
                for condition in (*rule["conditions"], *rule["exclusions"], *rule["exceptions"]):
                    slots = mappings.get(condition) if isinstance(mappings, dict) else None
                    if not isinstance(slots, list) or not slots or not all(
                        isinstance(slot, str) and slot in scenario["predicates"] for slot in slots
                    ):
                        gaps.append(f"No assigned predicate for Athena condition: {condition}")
            verdict = judgments.get(scenario["id"])
            if gaps:
                status = "unmappable" if scenario["expected_outcome"] is not None else "ambiguous"
            elif not verdict:
                status = "unverified"
                gaps.append("No independent validation verdict for this scenario.")
            else:
                checks = verdict["checks"].values()
                status = "rejected" if "fail" in checks else "ambiguous" if "unclear" in checks else "llm_validated"
                if status != "llm_validated":
                    gaps.append(verdict["reason"])
            row.update(validation_status=status, gaps=gaps, key_judgment=verdict)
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


def _validate(rules, scenarios, pages, vocabulary, *, reviewed):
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
