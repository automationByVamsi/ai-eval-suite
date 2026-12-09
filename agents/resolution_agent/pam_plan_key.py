"""Plan answer key: what Athena requires a handler to do for each outcome (actions, not decisions).

Drafted once per Athena page set and Domain Pack by CorteX, from the same pages the agent used.
Every obligation must quote its page; Python checks each quote word for word, and that every
action type and condition comes from the Domain Pack. Cached next to the decision-rule key.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Optional

from src.core.exceptions import ConfigError
from src.utils.adk_trace import state

from .pam_answer_key import InvalidCitation, _context, _hash, _normalize, _section_texts, _text, cache_files

PLAN_SCHEMA_VERSION = 1
PLAN_PROMPT_VERSION = 1
PLAN_DRAFT_ATTEMPTS = 3
STRENGTHS = {"required", "consider"}


def plan_manifest(trace: Any) -> dict:
    """The decision-key manifest plus the Domain Pack's action types, which the plan key depends on."""
    _, _, manifest = _context(trace)
    pack = state(trace, "domain_pack") or {}
    return {**manifest, "action_types_sha256": _hash(pack.get("action_types") or {})}


def plan_key_file(trace: Any, scope: str, folder: Path) -> Path:
    """Where the plan key for this scope and page set is cached."""
    pending, _ = cache_files(trace, scope, folder)
    stem = pending.name.split(".v")[0]
    return folder / f"{stem}.plan.v{PLAN_PROMPT_VERSION}.json"


def validate_plan(obligations: Any, pages: list, pack: dict) -> None:
    """Raise ConfigError (InvalidCitation for a quote that isn't on the page) when the key is unusable."""
    if not isinstance(obligations, list) or not obligations:
        raise ConfigError("The plan answer key needs a nonempty list of obligations.")
    outcomes = set(pack.get("outcome_classes") or {})
    action_types = set(pack.get("action_types") or {})
    predicates = pack.get("predicates") or {}
    page_text = {page["id"]: page["content"] for page in pages}
    seen = set()
    for item in obligations:
        if not isinstance(item, dict) or not _text(item.get("id")) or item["id"] in seen:
            raise ConfigError("Every plan obligation needs a unique string id.")
        seen.add(item["id"])
        where = f"plan obligation {item['id']!r}"
        if not isinstance(item.get("outcomes"), list) or not item["outcomes"] \
                or not set(item["outcomes"]) <= outcomes:
            raise ConfigError(f"{where}: outcomes must be Domain Pack outcome classes.")
        if item.get("action_type") is not None and item["action_type"] not in action_types:
            raise ConfigError(f"{where}: action_type {item['action_type']!r} is not a Domain Pack action type.")
        if item.get("strength") not in STRENGTHS:
            raise ConfigError(f"{where}: strength must be one of {sorted(STRENGTHS)}.")
        when = item.get("when")
        if not isinstance(when, list) or not all(
                isinstance(c, dict) and c.get("slot_id") in predicates and isinstance(c.get("values"), list)
                and c["values"] for c in when):
            raise ConfigError(f"{where}: every `when` condition needs a Domain Pack slot_id and values.")
        if not _text(item.get("description")):
            raise ConfigError(f"{where}: needs a description.")
        sources = item.get("sources")
        if not isinstance(sources, list) or not sources:
            raise ConfigError(f"{where}: needs at least one Athena citation.")
        for citation in sources:
            if not isinstance(citation, dict) or not all(_text(citation.get(f)) for f in ("doc_id", "section",
                                                                                           "passage")):
                raise ConfigError(f"{where}: each citation needs doc_id, section and passage.")
            source = page_text.get(str(citation["doc_id"]), "")
            if not any(_normalize(citation["passage"]) in text
                       for text in _section_texts(source, citation["section"])):
                raise InvalidCitation(f"Athena citation passage could not be found for {where}, document "
                                      f"{citation['doc_id']!r}, section {citation['section']!r}.")


def draft_plan(trace: Any, scope: str, generate: Callable[[str], str]) -> dict:
    """Ask CorteX for the obligations, validate them, and retry with the error when a check fails."""
    pages, vocabulary, _ = _context(trace)
    pack = state(trace, "domain_pack") or {}
    data = {"scope": scope, "documents": pages,
            "domain_pack": {**vocabulary, "action_types": pack.get("action_types") or {}}}
    prompt = Path(__file__).with_name("pam_plan_extraction.md").read_text(encoding="utf-8")
    source = "\n\nINPUT JSON\n" + json.dumps(data, ensure_ascii=False)
    correction, error = "", None
    for _ in range(PLAN_DRAFT_ATTEMPTS):
        try:
            reply = json.loads(generate(prompt + correction + source))
        except (ValueError, TypeError):
            error = ConfigError("CorteX did not return valid JSON for the plan answer key.")
            correction = "\n\nCORRECTION\nReturn only one JSON object, no prose or code fences."
            continue
        obligations = reply.get("obligations") if isinstance(reply, dict) else None
        try:
            validate_plan(obligations, pages, pack)
        except ConfigError as exc:
            error = exc
            correction = (f"\n\nCORRECTION\n{exc}\nReturn the full JSON again. Copy quotes verbatim from the "
                          "named section, and use only Domain Pack outcomes, action types and predicates.")
            continue
        return {"schema_version": PLAN_SCHEMA_VERSION, "prompt_version": PLAN_PROMPT_VERSION, "scope": scope,
                "manifest": plan_manifest(trace), "reviewed_by": None, "obligations": obligations}
    raise ConfigError(f"The plan answer key could not be drafted after {PLAN_DRAFT_ATTEMPTS} attempts: {error}")


def load_plan(trace: Any, path: Path) -> dict:
    """Read a cached plan key and check it still matches this run's pages and Domain Pack."""
    key = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(key, dict) or key.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise ConfigError("Unsupported plan answer-key schema.")
    if key.get("manifest") != plan_manifest(trace):
        raise ConfigError("The plan answer key is stale: the Athena pages or the Domain Pack changed. "
                          "Run with PAM_DRAFT=1 to redraft it.")
    pages, _, _ = _context(trace)
    validate_plan(key.get("obligations"), pages, state(trace, "domain_pack") or {})
    return key


def write_plan(trace: Any, scope: str, output: Path, generate: Optional[Callable[[str], str]] = None) -> dict:
    """Draft the plan key with CorteX and save it atomically. Returns the key."""
    models: list[str] = []
    if generate is None:
        from src.clients.cortex_client import deepeval_llm

        def generate(prompt: str) -> str:
            try:
                model = deepeval_llm()
                models.append(model.get_model_name())
                return model.generate(prompt)
            except Exception:
                raise ConfigError("CorteX plan extraction failed. Check the configured model and connection.") \
                    from None
    key = draft_plan(trace, scope, generate)
    if models:
        key["model"] = models[0]
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        candidate = Path(temporary) / output.name
        candidate.write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        candidate.replace(output)
    return key


def plan_key_for_run(trace: Any, scope: Optional[str], folder: Path, *, draft_missing: bool) -> dict:
    """The `pam_plan_key` field: the cached key, a fresh draft, or {"error": why} for the metric to report."""
    if not scope:
        return {"error": "No procedure scope for the plan answer key (set expected.pam_scope)."}
    path = plan_key_file(trace, scope, folder)
    try:
        if path.is_file():
            try:
                return _field(path, scope, load_plan(trace, path))
            except ConfigError:
                if not draft_missing:
                    raise
                path.replace(path.with_name(path.stem + f".stale-{os.getpid()}.json"))
        if draft_missing:
            return _field(path, scope, write_plan(trace, scope, path))
        return {"error": "No plan answer key yet. Run with PAM_DRAFT=1 and JUDGES=1 to draft one."}
    except ConfigError as exc:
        return {"error": str(exc)}


def _field(path: Path, scope: str, key: dict) -> dict:
    return {"path": str(path), "scope": scope, "version": key.get("prompt_version"), "content": key}
