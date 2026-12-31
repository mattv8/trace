"""A new commit on a pull request cancels the older run, and no other run is cancelled.

Runs for `development` must always finish. The release tag and release workflow
need a finished push run for each commit, so every run outside a pull request
gets its own group.
"""

import re
from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/ci.yml"


def test_only_pull_request_runs_share_a_group_and_cancel_older_ones():
    text = WORKFLOW.read_text()
    block = re.search(r"^concurrency:\n((?:  .*\n)+)", text, re.MULTILINE)
    assert block is not None
    fields = dict(line.strip().split(": ", 1) for line in block[1].splitlines())
    assert fields == {
        "group": "ci-${{ github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": "true",
    }
