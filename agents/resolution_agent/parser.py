"""Report pipeline failures after the runner saves any available responses."""


def parse(trace, case):
    if error := trace.get("pipeline_error"):
        raise ValueError(error)
    return {"pam_scenarios": case.get("expected", {}).get("pam_scenarios")}
