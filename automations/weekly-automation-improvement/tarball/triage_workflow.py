import datetime as dt
import uuid

from discovery import run_discovery
from finding_source import LaminarFindingSource
from work_destination import GitHubWorkDestination
from workflow_runtime import main as workflow_main
from workflow_runtime import run as run_workflow


def run_locked(config, state_dir, *, dry_run, limit, budget, credentials, retry=None):
    now = dt.datetime.now(dt.UTC)
    output = (
        state_dir
        / "runs"
        / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
    )
    output.mkdir(parents=True, mode=0o700)
    source = LaminarFindingSource(config, credentials)
    destination = GitHubWorkDestination(config, state_dir, output)
    return run_discovery(
        config,
        state_dir,
        output,
        source,
        destination,
        credentials,
        budget,
        dry_run=dry_run,
        limit=limit,
        retry=retry,
    )


def run(config, *, dry_run=False, limit=3, retry=None):
    return run_workflow(config, run_locked, dry_run=dry_run, limit=limit, retry=retry)


if __name__ == "__main__":
    workflow_main(run)
