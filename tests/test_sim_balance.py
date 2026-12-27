from types import SimpleNamespace

import numpy as np

from tracecad.sim import record as records


def test_settled_unknowns_are_reused_after_derivation():
    class CountedElements(dict):
        scans = 0

        def items(self):
            self.scans += 1
            return super().items()

    bodies = [SimpleNamespace(name="known", nodes=("A",), ends=(), opaque=False),
              SimpleNamespace(name="derived", nodes=("A",), ends=(), opaque=True),
              SimpleNamespace(name="left", nodes=("X", "Y"), ends=(), opaque=True),
              SimpleNamespace(name="right", nodes=("X", "Y"), ends=(), opaque=True)]
    balance = records._Balance(bodies, set())
    balance._elements = CountedElements(balance._elements)
    assert isinstance(balance._unknown, frozenset)
    assert not balance.knows(bodies[1], 0)
    previous = balance._unknown

    def again():
        assert balance._unknown is previous
        yield {"unused": (np.zeros(1),)}

    balance.settle(again())
    assert balance.knows(bodies[1], 0)
    assert not balance.knows(bodies[2], 0)
    expected = "The solver does not state the currents of left and right, and Kirchhoff's law does not determine them."
    scans = balance._elements.scans
    for _ in range(3):
        assert balance.knows(bodies[1], 0)
        assert not balance.knows(bodies[2], 0)
        assert balance._doubt("X", records._Extent()) == expected
    assert balance._elements.scans == scans
    balance.settle([{"unused": (np.zeros(1),)}])
    assert balance.knows(bodies[1], 0)
    assert not balance.knows(bodies[2], 0)
    assert balance._doubt("X", records._Extent()) == expected
