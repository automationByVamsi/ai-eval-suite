"""
Resolution Agent, REPS > 1: what changed between runs, side by side (no LLM). Added to the Consistency view under
the PAM rules and binding tables: each run's metric scores, the decision paths the PAM built, and the questions the
colleague would be asked. Rows that change between runs are tinted.
"""

from __future__ import annotations

from src.core.results import PASS, SKIP, CaseResult
from src.reporting import dashboard_parts as ui


def ra_consistency_extras(reps: list[CaseResult]) -> str:
    """The three tables, or "" when the case is not a Resolution Agent case."""
    if not any((c.details or {}).get("resolution_result") for c in reps):
        return ""
    heads = "".join(f'<th class="pc-cell">Run {c.rep + 1}</th>' for c in reps)
    out = [_metrics(reps, heads)]
    out.append(_presence("Decision paths the PAM built", "pam_decision_paths", reps, heads,
                         "A path missing from a run means the PAM did not build that route in that run."))
    out.append(_presence("Questions the colleague is asked", "question_labels", reps, heads,
                         "A question that comes and goes changes what the colleague sees."))
    return "".join(x for x in out if x)


def _metrics(reps: list[CaseResult], heads: str) -> str:
    names = list(dict.fromkeys(r.name for c in reps for r in ui.split(c)[0]))
    rows = []
    for name in names:
        cells = []
        for c in reps:
            r = next((x for x in c.results if x.name == name), None)
            if r is None or (r.status == SKIP and r.score is None):
                cells.append(('<td class="pc-cell pc-na">–</td>', "–"))
            else:
                shown = f"{r.score:.2f}" if r.score is not None else r.status
                cells.append((f'<td class="pc-cell {"pc-ok" if r.status == PASS else "pc-no"}" '
                              f'title="{ui.esc(r.reason)}">{ui.esc(shown)}</td>', shown))
        varies = len({s for _, s in cells}) > 1
        rows.append(f'<tr class="{"differs" if varies else ""}"><td>{ui.esc(ui.label(name))}</td>'
                    + "".join(h for h, _ in cells) + "</tr>")
    return _table("Evaluation metrics in each run", heads, rows, "Hover a score for the reason.")


def _presence(title: str, field: str, reps: list[CaseResult], heads: str, note: str) -> str:
    per_run = [set(_items((c.details or {}).get(field))) for c in reps]
    items = list(dict.fromkeys(i for c in reps for i in _items((c.details or {}).get(field))))
    if not items:
        return ""
    rows, changed = [], 0
    for item in items:
        here = [item in run for run in per_run]
        varies = len(set(here)) > 1
        changed += varies
        rows.append(f'<tr class="{"differs" if varies else ""}"><td>{ui.esc(item)}</td>'
                    + "".join('<td class="pc-cell pc-ok">✓</td>' if h else '<td class="pc-cell pc-no">✗</td>'
                              for h in here) + "</tr>")
    note = f"{len(items) - changed} of {len(items)} the same in every run. {note}"
    return _table(title, heads, rows, note)


def _items(value) -> list[str]:
    return [str(v) for v in value if v] if isinstance(value, list) else []


def _table(title: str, heads: str, rows: list[str], note: str) -> str:
    return (f'<div class="card-label" style="margin-top:14px">{ui.esc(title)}</div>'
            f'<div class="caption">{ui.esc(note)}</div><div class="grid-wrap"><table class="grid"><thead><tr><th></th>'
            f'{heads}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')
