import uuid

from common import timestamp

EMPTY_EVENT = str(uuid.UUID(int=0))
IN_PROGRESS = ""


def newest(previous, observed):
    if previous is None or observed[:2] > previous[:2]:
        return observed
    if observed[:2] == previous[:2] and observed[2] != previous[2]:
        if previous[2] == IN_PROGRESS:
            return observed
        if observed[2] == IN_PROGRESS:
            return previous
        # Conflicting terminal observations cannot establish an eligible event.
        return (*previous[:2], None)
    return previous


def latest_events(runs):
    latest = {}
    for run in runs:
        trace = run["trace_id"]
        event = run.get("event_id")
        if run["status"] in ("PENDING", "PROCESSING"):
            event = IN_PROGRESS
        elif run["status"] != "COMPLETED" or event in ("", EMPTY_EVENT):
            event = None
        observed = (
            timestamp(run["updated_at"]).isoformat(timespec="microseconds"),
            run["run_id"],
            event,
        )
        latest[trace] = newest(latest.get(trace), observed)

    return {trace: observation[2] for trace, observation in latest.items()}
