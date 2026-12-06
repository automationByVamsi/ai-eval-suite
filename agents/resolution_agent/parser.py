"""Report pipeline failures after the runner saves any available responses."""


def parse(trace, case):
    if error := trace.get("pipeline_error"):
        raise ValueError(error)
    return {}
