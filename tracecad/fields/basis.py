"""A whole course as a few patterns, each with its own strength at every moment, and as few moments as straight lines allow."""

from dataclasses import dataclass

import numpy as np

_QUIET = 0.02  # Moments with less than this share of the strongest one are measured against it instead of themselves.


@dataclass(frozen=True)
class Metric:
    """The size of a mixture x of patterns is |root.T @ x|. `inverse` undoes the root."""

    root: np.ndarray
    inverse: np.ndarray

    @classmethod
    def even(cls, count: int) -> "Metric":
        return cls(np.eye(count), np.eye(count))

    @classmethod
    def of(cls, form: np.ndarray) -> "Metric":
        """From a symmetric form that is never negative. Mixtures without size count as nothing."""
        values, turn = np.linalg.eigh((form + form.T) / 2)
        kept = values > 1e-12 * max(values.max(initial=0.0), 1e-300)
        size = np.sqrt(values[kept])
        return cls(turn[:, kept] * size, turn[:, kept] / size)


@dataclass(frozen=True)
class Reduced:
    """Mixtures of the former patterns [former, new], the course of each [new, moment] and the worst relative error."""

    mixing: np.ndarray
    course: np.ndarray
    error: float


def reduce(course: np.ndarray, metric: Metric, error: float, most: int, against: np.ndarray | None = None) -> Reduced:
    """As few patterns as the error allows at every moment, relative to `against` or else to the course itself."""
    sized = metric.root.T @ course
    strength = np.linalg.norm(sized, axis=0)
    if against is None:
        against = np.maximum(strength, _QUIET * strength.max(initial=0.0))
    weighted = np.divide(sized, against, out=np.zeros_like(sized), where=against > 0)
    if np.iscomplexobj(weighted):
        weighted = np.concatenate([weighted.real, weighted.imag], axis=1)
    left, _, _ = np.linalg.svd(weighted, full_matrices=False)
    caught = np.cumsum((left.T @ weighted) ** 2, axis=0)
    missed = np.sqrt(np.maximum((weighted**2).sum(axis=0) - caught, 0.0)).max(axis=1, initial=0.0)
    enough = np.flatnonzero(missed <= error)
    count = min(int(enough[0]) + 1 if len(enough) else len(missed), most, len(missed))
    if not count or not strength.any():
        return Reduced(np.zeros((len(course), 0)), sized[:0], 0.0)
    left = left[:, :count]
    return Reduced(metric.inverse @ left, left.T @ sized, float(missed[count - 1]))


def thinned(axis: np.ndarray, course: np.ndarray, against: np.ndarray, error: float, most: int) -> np.ndarray:
    """The samples to keep so that straight lines between them miss no other by more than this share of `against`."""
    kept = np.unique([0, len(axis) - 1])
    while len(kept) < min(most, len(axis)):
        missed = np.linalg.norm(between(axis, course, kept), axis=0) / against
        if missed.max() <= error:
            break
        stretch = np.searchsorted(kept, np.arange(len(axis)), side="right")
        order = np.lexsort((-missed, stretch))
        worst = order[np.unique(stretch[order], return_index=True)[1]]
        worst = worst[missed[worst] > error]
        worst = worst[np.argsort(-missed[worst])][:most - len(kept)]
        kept = np.union1d(kept, worst)
    return kept


def between(axis: np.ndarray, course: np.ndarray, kept: np.ndarray) -> np.ndarray:
    """What straight lines between the kept samples make of a course [pattern, sample], less the course itself."""
    return np.stack([np.interp(axis, axis[kept], row[kept]) for row in course]) - course if len(course) else course


def strength_of(course: np.ndarray) -> np.ndarray:
    """What an error at each moment is measured against."""
    strength = np.linalg.norm(course, axis=0)
    return np.maximum(strength, max(_QUIET * strength.max(initial=0.0), 1e-300))
