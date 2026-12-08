"""Command line behind every `make` target (`python -m src <command>`).

Exit code is 0 when everything passed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import sys

from src.core.agent_config import list_agents, load_agent
from src.core.exceptions import ConfigError
from src.core.results import load_run, recent_runs
from src.fields.preview import preview
from src.importers.cases import import_cases
from src.onboarding.doctor import run_doctor
from src.onboarding.new_agent import create_agent
from src.reporting.console import print_release, print_run, print_verdict
from src.reporting.release import gate
from src.reporting.summary import print_summary, summarise
from src.runners.suite_runner import run_suite
from src.synthesizer import generator
from src.verdict.baseline import save_baseline
from src.verdict.compare import compare, save_verdict


def build_parser() -> argparse.ArgumentParser:
    """Build the argparse parser with one subcommand per `make` target."""
    parser = argparse.ArgumentParser(prog="python -m src", description="Evaluate AI agents.")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="check Python env, Pegasus, env files, certificates and CORTEX")
    doctor.add_argument("--no-ping", action="store_true", help="skip the test call to CORTEX")
    commands.add_parser("list", help="show agents and their suites")

    draft = commands.add_parser("pam-draft", help="draft Athena rules from a saved Resolution Agent trace using CorteX")
    draft.add_argument("--trace", required=True, help="saved standalone Resolution Agent trace JSON")
    draft.add_argument("--scope", required=True, help="stable business scope for the answer key")
    draft.add_argument("--out", required=True, help="write the generated answer key to this new JSON file")
    draft.add_argument("--issue", help="generalized issue statement to send in place of the trace statement")

    new = commands.add_parser("new-agent", help="create agents/<name>/ from the template")
    new.add_argument("name")
    new.add_argument("--input-field", default="question", help="test case input key sent to the agent")

    for name, text in [("sources", "fetch synthesizer documents into agents/<agent>/synth/cache/"),
                       ("goldens", "generate test cases from the synthesizer documents")]:
        cmd = commands.add_parser(name, help=text)
        cmd.add_argument("agent")
        cmd.add_argument("--group", action="append", help="only this group/domain (repeatable, or comma-separated)")
        cmd.add_argument("--ids", nargs="+", help="only these document ids")
        if name == "goldens":
            cmd.add_argument("--styles", nargs="+", help="only these styles from synth.yaml (default: all)")
            cmd.add_argument("--replace", action="store_true",
                             help="clear the folders being generated into (after generation succeeds)")

    summary = commands.add_parser("summary", help="rates of every check and judge across saved runs")
    summary.add_argument("agent")
    summary.add_argument("suite")
    summary.add_argument("--last", type=int, default=1, help="the N most recent runs of this agent + suite")
    summary.add_argument("--run", action="append", dest="runs", help="a run id instead (repeatable)")

    fields = commands.add_parser("fields", help="show what fields.yaml (and the checks) give for saved traces")
    fields.add_argument("agent")
    fields.add_argument("--suite", default="sanity", help="whose saved traces to read (default: sanity)")
    fields.add_argument("--case", action="append", dest="cases", help="only this test_case_id (repeatable)")
    fields.add_argument("--trace", help="read this trace file instead")

    imp = commands.add_parser("import-cases", help="turn a spreadsheet of test cases into test case JSON files")
    imp.add_argument("agent")
    imp.add_argument("file", help=".xlsx or .csv")
    imp.add_argument("--mapping", help="agents/<agent>/importers/<mapping>.yaml (default: the only one)")
    imp.add_argument("--sheet", help="sheet name (default: the mapping's sheet, else the first sheet)")
    imp.add_argument("--dry-run", action="store_true", help="show what would be written, write nothing")

    exp = commands.add_parser("export-cases", help="test case JSON files -> one formatted Excel workbook")
    exp.add_argument("agent")
    exp.add_argument("--suite", help="only this suite (default: every suite, one sheet each)")
    exp.add_argument("--out", help="where to write the .xlsx (default outputs/exports/)")

    review = commands.add_parser("review-sheet", help="Excel sheet of a run's answers for SMEs to mark")
    review.add_argument("agent")
    review.add_argument("suite")
    review.add_argument("--run", default="latest", help="'latest' (default) or a run id")
    review.add_argument("--out", help="where to write the .xlsx (default outputs/review/<run id>.xlsx)")
    report = commands.add_parser("report", help="one run as a self-contained HTML report (the dashboard, offline)")
    report.add_argument("agent")
    report.add_argument("suite")
    report.add_argument("--run", default="latest", help="'latest' (default) or a run id")
    report.add_argument("--out", help="where to write the .html (default outputs/reports/<run id>.html)")
    cal = commands.add_parser("calibrate", help="compare the judges with an SME-marked review sheet")
    cal.add_argument("file")

    for name, text in [("run", "run a suite and report pass/fail"),
                       ("baseline", "run (or reuse a run) and save it as the baseline"),
                       ("verdict", "run (or reuse a run) and compare it with the baseline")]:
        cmd = commands.add_parser(name, help=text)
        cmd.add_argument("agent")
        cmd.add_argument("suite")
        cmd.add_argument("--reps", type=int, default=1, help="run every case N times (use 3-5 for baselines)")
        cmd.add_argument("--metrics", nargs="+", help="only these judges this time (default: the suite's)")
        cmd.add_argument("--build", default="", help="build/version label stored with the results")
        cmd.add_argument("--offline", action="store_true", help="reuse saved traces, don't call the agent")
        cmd.add_argument("--no-judges", action="store_true", help="disable LLM judges")
        cmd.add_argument("--draft-missing", action="store_true", help="allow a model to draft missing answer keys")
        cmd.add_argument("--case", action="append", dest="cases", help="only this test_case_id (repeatable)")
        if name != "run":
            cmd.add_argument("--from-run", help="use a saved run ('latest' or a run id) instead of running")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit code."""
    args = build_parser().parse_args(argv)

    if args.command == "doctor":
        return run_doctor(ping=not args.no_ping)

    if args.command == "pam-draft":
        from pathlib import Path

        from agents.resolution_agent.pam_answer_key import save_draft

        save_draft(Path(args.trace), Path(args.out), args.scope, issue=args.issue)
        print(f"Generated answer key saved at {args.out}")
        return 0

    if args.command == "list":
        for agent_name in list_agents():
            agent = load_agent(agent_name)
            for suite in agent.suites.values():
                print(f"{agent_name:<24} {suite.name:<12} metrics: {', '.join(suite.metrics) or '-'}")
        return 0

    if args.command == "new-agent":
        create_agent(args.name, args.input_field)
        return 0

    if args.command in ("sources", "goldens"):
        # GROUP="A,B" from make arrives as one value; --group can also be repeated.
        groups = [g.strip() for value in args.group or [] for g in value.split(",") if g.strip()] or None
        if args.command == "sources":
            generator.fetch_sources(args.agent, groups, args.ids)
        else:
            styles = [x for value in args.styles or [] for x in value.replace(",", " ").split()] or None
            generator.generate_goldens(args.agent, groups, args.ids, replace=args.replace, styles=styles)
        return 0

    if args.command == "summary":
        runs = [load_run(r) for r in args.runs] if args.runs else recent_runs(args.agent, args.suite, args.last)
        for run in runs:
            ok = sum(c.status == "pass" for c in run.cases)
            print(f"  {run.run_id}  build={run.build or '-'}  {ok}/{len(run.cases)} cases passed")
        reps = sum(len(r.cases) for r in runs)
        print_summary(summarise(runs), f"Rates over {len(runs)} run(s), {reps} case runs")
        print()
        return 0

    if args.command == "fields":
        return preview(args.agent, args.suite, args.cases, args.trace)

    if args.command == "review-sheet":
        from pathlib import Path

        from src.reporting.calibration import review_sheet
        out = review_sheet(load_run(args.run, args.agent, args.suite), Path(args.out) if args.out else None,
                           load_agent(args.agent).review_sheet)
        print(f"Review sheet: {out}\nAsk the SME to fill the yellow columns (pass / fail + notes), "
              f"then: make calibrate FILE={out}")
        return 0

    if args.command == "report":
        from pathlib import Path

        from src.reporting.html_report import write_report
        out = write_report(load_run(args.run, args.agent, args.suite), Path(args.out) if args.out else None)
        print(f"HTML report: {out}\nOne file: open it in any browser, or attach it to share (no Streamlit needed).")
        return 0

    if args.command == "calibrate":
        from pathlib import Path

        from src.reporting.calibration import calibrate, print_calibration
        print_calibration(calibrate(Path(args.file)), Path(args.file))
        return 0

    if args.command == "export-cases":
        from src.exporters.cases import export_cases
        export_cases(args.agent, args.suite, args.out)
        return 0

    if args.command == "import-cases":
        import_cases(args.agent, args.file, mapping=args.mapping, sheet=args.sheet, dry_run=args.dry_run)
        return 0

    if getattr(args, "from_run", None):
        run = load_run(args.from_run, args.agent, args.suite)
    else:
        run = run_suite(args.agent, args.suite, offline=args.offline, reps=args.reps, build=args.build,
                        metrics=args.metrics,
                        judges=not args.no_judges, case_ids=args.cases, draft_missing=args.draft_missing)
        print_run(run)

    if getattr(args, "from_run", None):
        print_release(run)
    if args.command == "run":
        return 0 if run.passed else 1
    if args.command == "baseline":
        path = save_baseline(run)
        print(f"Baseline saved: {path} (+ {path.with_suffix('.run.json').name}, every case in full) "
              f"— commit both so the team shares them")
        return 0
    passed, rows, baseline = compare(run)
    print_verdict(run, passed, rows, baseline)
    targets_met, _ = gate(run)
    if not targets_met:
        print("VERDICT: FAIL — release targets missed (see Targets above)")
    save_verdict(run, passed, rows, baseline, targets_met)
    print(f"See it in the dashboard: make dashboard  (run {run.run_id}, marked VERDICT)\n")
    return 0 if passed and targets_met else 1


def run_cli() -> int:
    """Run main(), printing framework errors as one line instead of a traceback."""
    try:
        return main()
    except (ConfigError, FileNotFoundError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
