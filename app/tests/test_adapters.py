from app.adapters.mqtt_adapter import MqttBackend


def test_extract_state_from_json_occupancy():
    payload = b'{"occupancy": true, "battery": 87}'
    assert MqttBackend._extract_state(payload) == "True"


def test_extract_state_from_json_contact():
    payload = b'{"contact": false, "linkquality": 120}'
    assert MqttBackend._extract_state(payload) == "False"


def test_extract_state_prefers_first_known_key():
    payload = b'{"occupancy": true, "state": "ON"}'
    assert MqttBackend._extract_state(payload) == "True"


def test_extract_state_from_plain_text():
    payload = b"ON"
    assert MqttBackend._extract_state(payload) == "ON"


def test_extract_state_returns_none_for_irrelevant_json():
    payload = b'{"battery": 87, "linkquality": 120}'
    assert MqttBackend._extract_state(payload) is None
