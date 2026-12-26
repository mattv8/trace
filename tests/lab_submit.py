"""Lab runs without a server, through the queue: start one, wait for its end and answer as the page or simulation_submit does."""

from tracecad import lab, lab_runs
from tracecad.lab_runs import answers
from tracecad.lab_runs.ending import SUBMISSION
from tracecad.sim import tools

PATIENCE_S = 300


def _ended(store, order):
    run = lab_runs.runs_of(store).start(order)
    run.finished.result(timeout=PATIENCE_S)
    if run.error is not None:
        raise run.error
    return run


def run_report(store, name, revision, settings):
    """The report of a run that is done."""
    run = _ended(store, lab.order(store, name, lab.Run(revision=revision, settings=settings)))
    assert run.state == "done", run.reason
    return run.report


def submit(store, name, revision, settings, *, hosted=False):
    run = _ended(store, lab.order(store, name, tools.submission(store, name, revision, settings, hosted=hosted), kind=SUBMISSION))
    return answers.answer(store, name, lab_runs.runs_of(store).row(run), hosted=hosted)
