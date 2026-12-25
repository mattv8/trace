"""Small dense linear systems for the extractor."""

import math

Matrix = list[list[float]]

_LIFT = 1e-9
_RATIO_ERROR = 1e-9


def solve(matrix: list[list[float]], columns: list[list[float]]) -> list[list[float]]:
    """Solve for several right-hand sides, given as columns, by elimination with partial pivoting."""
    size = len(matrix)
    rows = [[*row, *(column[i] for column in columns)] for i, row in enumerate(matrix)]
    width = size + len(columns)
    for i in range(size):
        pivot = max(range(i, size), key=lambda j: abs(rows[j][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        # Partial pivoting can select a negative off-diagonal coefficient.
        if rows[i][i] == 0 or not math.isfinite(rows[i][i]):
            raise ValueError("singular system")
        scale = rows[i][i]
        for j in range(i, width):
            rows[i][j] /= scale
        for k in range(size):
            if k != i:
                factor = rows[k][i]
                for j in range(i, width):
                    rows[k][j] -= factor * rows[i][j]
    return [[rows[i][size + k] for i in range(size)] for k in range(len(columns))]


def plus(one: Matrix, other: Matrix, factor: float = 1.0) -> Matrix:
    return [[a + factor * b for a, b in zip(*rows)] for rows in zip(one, other)]


def least_ratio(numerator: Matrix, denominator: Matrix) -> float:
    """The smallest ratio of two quadratic forms over all vectors: their smallest generalised eigenvalue, never rounded up.

    Loops that are the same in both forms count once, and loops that vanish in both do not count.
    """
    if numerator == denominator:
        return 1.0
    loops = list(zip(numerator, denominator))
    kept = [k for k, loop in enumerate(loops) if loop not in loops[:k] and any(map(any, loop))]
    above = [[numerator[i][j] for j in kept] for i in kept]
    # A larger denominator and a smaller numerator can only lower the ratio, and this outweighs all rounding.
    below = [[denominator[i][j] * (1 + _LIFT) if i == j else denominator[i][j] for j in kept] for i in kept]
    above = [[value * (1 - _LIFT) if i == j else value for j, value in enumerate(row)] for i, row in enumerate(above)]
    if not positive_definite(above):
        return 0.0
    low, high = 0.0, min(above[k][k] / below[k][k] for k in range(len(kept)))
    while high - low > _RATIO_ERROR * high:
        middle = (low + high) / 2
        if positive_definite([[a - middle * b for a, b in zip(*rows)] for rows in zip(above, below)]):
            low = middle
        else:
            high = middle
    return low


def positive_definite(matrix: list[list[float]]) -> bool:
    """Whether a symmetric matrix has a Cholesky factor, so its network cannot generate energy."""
    lower: list[list[float]] = []
    for i, row in enumerate(matrix):
        current = []
        for j in range(i + 1):
            rest = row[j] - sum(a * b for a, b in zip(current, lower[j] if j < i else current))
            if j < i:
                current.append(rest / lower[j][j])
            elif rest <= 0:
                return False
            else:
                current.append(math.sqrt(rest))
        lower.append(current)
    return True
