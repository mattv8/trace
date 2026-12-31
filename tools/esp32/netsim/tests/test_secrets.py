import pytest
from netsim import secrets


def test_load_requires_ready(tmp_path):
    with pytest.raises(FileNotFoundError):
        secrets.load(tmp_path)
