"""Native job replacements for tests that do not exercise KiCad."""


def fake_native_checks(source_copy, output, kind, **options):
    return {"status": "ready", "findings": []}


def patch_native_checks(monkeypatch):
    monkeypatch.setattr("tracecad.jobs.run_job", fake_native_checks)
