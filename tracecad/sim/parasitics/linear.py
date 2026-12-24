"""Small dense linear systems for the extractor."""

import math

Matrix = list[list[float]]

_LIFT = 1e-9  # Raises both forms a little, so that rounding does not decide where they vanish.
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


def least_ratio(numerator: Matrix, denominator: Matrix) -> float:
    """The smallest ratio of two positive quadratic forms over all vectors: their smallest generalised eigenvalue.

    Vectors that make both forms vanish do not count.
    """
    size = range(len(numerator))
    lifted = [[[value * (1 + _LIFT) if i == j else value for j, value in enumerate(row)] for i, row in enumerate(matrix)]
              for matrix in (numerator, denominator)]
    low, high = 0.0, min(numerator[k][k] / denominator[k][k] for k in size)
    while high - low > _RATIO_ERROR * high:
        middle = (low + high) / 2
        if positive_definite([[above - middle * below for above, below in zip(*rows)] for rows in zip(*lifted)]):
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
