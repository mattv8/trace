"""Registered built-in circuit models."""

from .garage.model import GARAGE
from .led import LED

CIRCUIT_MODELS = (GARAGE, LED)


def legacy_acceptance_profile():
    from .garage.firmware import acceptance_profile

    return acceptance_profile()


def legacy_evidence_policy():
    from .garage import evidence_policy

    return evidence_policy
