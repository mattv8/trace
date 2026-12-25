"""simulation_submit without a server: start a run, wait for its end and answer as the tool does."""

from tracecad import lab, lab_runs
from tracecad.lab_runs import answers
from tracecad.lab_runs.ending import SUBMISSION
from tracecad.sim import tools


def submit(store, name, revision, settings, *, hosted=False):
    order = lab.order(store, name, tools.submission(store, name, revision, settings, hosted=hosted), kind=SUBMISSION)
    runs = lab_runs.runs_of(store)
    run = runs.start(order)
    run.finished.result(timeout=60)
    if run.error is not None:
        raise run.error
    return answers.answer(store, name, runs.row(run), hosted=hosted)
