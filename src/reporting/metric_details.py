"""
Readable detail for metrics that return structured diagnostics, for the HTML report.
Today: PAM scenario verdicts (M01, details["scenarios"]) and the input sweep (M02, details["counts"]).
Any other metric returns "", so its report stays as it was.
"""

from __future__ import annotations

from typing import Any

from src.reporting import dashboard_parts as ui

RESULT_KIND = {"pass": "good-soft", "fail": "bad-soft", "non_evaluable": "warn-soft", "athena_undecided": "plain"}
BUCKETS = [("agree", "Agree", "good-soft"), ("disagree", "Different outcome", "bad-soft"),
           ("pam_missing", "No PAM path", "bad-soft"), ("pam_conflict", "Conflicting PAM paths", "bad-soft"),
           ("pam_only", "PAM decides, Athena silent", "warn-soft"),
           ("reference_conflict", "Athena rules overlap", "warn-soft"), ("both_undecided", "Both undecided", "plain")]


def metric_details_html(result: Any) -> str:
    """The detail block for one result, or "" when the metric has none."""
    details = result.details or {}
    if isinstance(details.get("scenarios"), list):
        return _scenarios(result, details)
    if isinstance(details.get("counts"), dict) and "condition_comparison" in details:
        return _sweep(details)
    return ""


def _scenarios(result: Any, d: dict) -> str:
    chips = "".join(ui.chip(text, kind) for text, kind in [
        (f"{d.get('passed', 0)} passed", "good-soft"), (f"{d.get('failed', 0)} failed", "bad-soft"),
        (f"{d.get('non_evaluable', 0)} not scored", "warn-soft"),
        (f"{d.get('athena_undecided', 0)} undecided by Athena", "plain"),
        (f"{d.get('scored_with_assumptions', 0)} with assumptions", "plain")] if not text.startswith("0 "))
    rows = "".join(
        f'<tr><td class="mono">{ui.esc(r["id"])}</td>'
        f'<td>{ui.chip(r["status"].replace("_", " "), RESULT_KIND.get(r["status"], "plain"))}</td>'
        f'<td>{ui.esc(r.get("expected_outcome") or "—")}</td><td>{ui.esc(_outcome(r.get("actual_outcome")))}</td>'
        f'<td class="mono">{ui.esc(", ".join(str(p["path_id"]) for p in r.get("matched_paths") or []) or "—")}</td>'
        f'<td class="why">{ui.esc(r.get("reason") or "")}'
        f'{_small(r.get("description"))}</td></tr>'
        for r in d["scenarios"])
    return (f'<div class="md-block"><div class="card-label">{ui.esc(ui.label(result.name))} · scenarios'
            f'<span class="count">{chips}</span></div><div class="grid-wrap scroll-lg"><table class="grid">'
            '<tr><th>Scenario</th><th>Result</th><th>Expected</th><th>PAM outcome</th><th>PAM path</th>'
            f'<th>Why</th></tr>{rows}</table></div></div>')


def _sweep(d: dict) -> str:
    counts = d.get("counts") or {}
    coverage = d.get("reference_coverage")
    chips = (ui.chip(f"{d.get('combinations', 0)} combinations", "accent")
             + (ui.chip(f"Athena coverage {coverage:.0%}", "good-soft" if coverage >= 0.95 else "warn-soft")
                if isinstance(coverage, (int, float)) else ""))
    tiles = "".join(f'<span class="tile">{ui.chip(str(counts.get(key, 0)), kind)}<span>{ui.esc(name)}</span></span>'
                    for key, name, kind in BUCKETS if counts.get(key) or key == "agree")
    parts = [f'<div class="card-label">Pam reference agreement · every input combination<span class="count">'
             f'{chips}</span></div><div class="tiles">{tiles}</div>']

    rows = "".join(
        f'<tr><td class="mono">{ui.esc(r["rule"])}</td><td>{ui.esc(r.get("outcome") or "—")}</td>'
        f'<td class="mono">{ui.esc(r.get("closest_pam_path") or "—")}</td>'
        f'<td>{_list(r.get("missing_in_pam"), "bad")}</td><td>{_list(r.get("extra_in_pam"), "warn")}</td>'
        f'<td>{_list(r.get("unexpressed"), "muted")}</td></tr>'
        for r in d.get("condition_comparison") or [])
    if rows:
        parts.append('<div class="sub-title">Athena rule vs closest PAM path</div><div class="grid-wrap">'
                     '<table class="grid"><tr><th>Athena rule</th><th>Outcome</th><th>Closest PAM path</th>'
                     '<th>Missing in PAM</th><th>Extra in PAM</th><th>No Domain Pack predicate</th></tr>'
                     f'{rows}</table></div>')
    if unconfirmed := d.get("pam_paths_not_confirmed"):
        parts.append(f'<div class="caption">PAM paths no Athena rule confirmed: '
                     f'<span class="mono">{ui.esc(", ".join(unconfirmed))}</span></div>')
    if skipped := d.get("skipped_rules"):
        parts.append('<div class="caption">Athena rules not used: '
                     + ui.esc("; ".join(f"{r['id']}: {r['reason']}" for r in skipped)) + "</div>")

    for key, name, kind in BUCKETS[1:]:
        examples = (d.get("examples") or {}).get(key)
        if not examples:
            continue
        slots = list(examples[0]["inputs"])
        head = "".join(f"<th>{ui.esc(s.replace('_', ' '))}</th>" for s in slots)
        body = "".join(
            "<tr>" + "".join(f"<td>{ui.esc(_value(e['inputs'].get(s)))}</td>" for s in slots)
            + f'<td>{ui.esc(", ".join(e.get("athena_outcome") or []) or "—")}</td>'
            f'<td>{ui.esc(", ".join(e.get("pam_outcome") or []) or "—")}</td>'
            f'<td class="mono">{ui.esc(", ".join(str(p) for p in e.get("pam_paths") or []) or "—")}</td></tr>'
            for e in examples)
        parts.append(f'<div class="sub-title">{ui.chip(name, kind)} examples</div><div class="grid-wrap">'
                     f'<table class="grid compact"><tr>{head}<th>Athena</th><th>PAM</th><th>PAM path</th></tr>'
                     f'{body}</table></div>')
    return '<div class="md-block">' + "".join(parts) + "</div>"


def _outcome(value: Any) -> str:
    return " / ".join(value) if isinstance(value, list) else (value or "—")


def _value(value: Any) -> str:
    return {True: "yes", False: "no"}.get(value, str(value)) if isinstance(value, bool) else str(value)


def _list(values: Any, kind: str) -> str:
    items = values or []
    return "".join(ui.chip(str(v), f"{kind}-soft" if kind != "muted" else "plain") for v in items) or "—"


def _small(text: Any) -> str:
    return f'<div class="caption">{ui.esc(text)}</div>' if text else ""


DETAILS_CSS = """
.md-block { margin-top:10px; }
.sub-title { font-size:12.5px; font-weight:700; color:var(--ink-2); margin:12px 0 6px; }
.scroll-lg { max-height:460px; overflow:auto; }
.tiles { display:flex; flex-wrap:wrap; gap:8px; margin:6px 0 4px; }
.tile { display:inline-flex; gap:6px; align-items:center; font-size:12.5px; color:var(--ink-2);
  background:var(--surface-2); border:1px solid var(--border); border-radius:8px; padding:4px 8px; }
table.grid.compact td, table.grid.compact th { font-size:12px; padding:4px 8px; white-space:nowrap; }
.md-block table.grid td { vertical-align:top; }
.md-block table.grid td.mono { word-break:break-word; max-width:240px; }
.md-block table.grid td.why { min-width:300px; }
"""
