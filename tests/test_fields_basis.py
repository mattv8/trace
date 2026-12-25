"""Few patterns for a whole course, with the error at the worst moment."""

import numpy as np
import pytest

from tracecad.fields.basis import Metric, reduce, thinned


def _course():
    rng = np.random.default_rng(3)
    t = np.linspace(0, 1, 3000)
    few = np.stack([np.sin(7 * t), np.exp(-9 * t), t**2, 0.05 * np.cos(40 * t)])
    return t, rng.normal(size=(30, 4)) @ few


def test_the_course_comes_back_within_the_stated_error():
    _, course = _course()
    reduced = reduce(course, Metric.even(30), 0.01, 16)
    back = reduced.mixing @ reduced.course
    worst = (np.linalg.norm(back - course, axis=0) / np.linalg.norm(course, axis=0)).max()
    assert len(reduced.course) <= 4
    assert worst <= max(reduced.error, 1e-9) * (1 + 1e-6) <= 0.01


def test_too_few_patterns_are_admitted():
    _, course = _course()
    reduced = reduce(course, Metric.even(30), 0.0001, 1)
    assert len(reduced.course) == 1 and reduced.error > 0.05


def test_complex_currents_share_real_patterns():
    rng = np.random.default_rng(4)
    course = rng.normal(size=(12, 2)) @ (rng.normal(size=(2, 40)) + 1j * rng.normal(size=(2, 40)))
    reduced = reduce(course, Metric.even(12), 1e-6, 16)
    assert np.isrealobj(reduced.mixing) and np.iscomplexobj(reduced.course)
    np.testing.assert_allclose(reduced.mixing @ reduced.course, course, atol=1e-9)


def test_moments_are_kept_where_something_happens():
    t = np.concatenate([np.linspace(0, 1, 5000), 1 + np.linspace(1e-6, 1e-3, 500), np.linspace(1.002, 2, 5000)])
    course = np.stack([np.clip((t - 1) / 5e-4, 0, 1), np.sin(3 * t)])
    kept = thinned(t, course, np.ones(len(t)), 0.01, 2000)
    assert len(kept) < 100 and kept[0] == 0 and kept[-1] == len(t) - 1
    back = np.stack([np.interp(t, t[kept], row[kept]) for row in course])
    assert np.linalg.norm(back - course, axis=0).max() == pytest.approx(0, abs=0.011)
