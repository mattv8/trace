import pytest
from netsim import pki, secrets


def test_load_requires_ready(tmp_path):
    with pytest.raises(FileNotFoundError):
        secrets.load(tmp_path)


def test_load_generated_secrets(tmp_path):
    pki.generate(tmp_path, "TraceNet")
    result = secrets.load(tmp_path)
    assert result.board.user == "garage_board"
    assert result.ha.user == "garage_ha"
    if result.provision["mqtt"]["password"] != result.board.password:
        pytest.fail("provisioned MQTT password differs from board account", pytrace=False)
    if "password=" in repr(result.board):
        pytest.fail("account representation exposes password", pytrace=False)
    if "ota_token=" in repr(result) or "provision=" in repr(result):
        pytest.fail("secrets representation exposes sensitive fields", pytrace=False)
    assert result.ca.is_file()
    assert result.broker_cert.is_file()
    assert result.broker_key.is_file()
    assert result.device_cert.is_file()
    assert result.device_key.is_file()
    assert result.signing_key.is_file()
    assert result.signing_public_key.is_file()
    if len(result.ota_token) != 64:
        pytest.fail("invalid token length", pytrace=False)
