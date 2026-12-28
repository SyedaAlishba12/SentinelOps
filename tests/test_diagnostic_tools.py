import json

from agents.diagnostic_tools import DiagnosticToolbox


def test_inspect_configuration_description_explains_key_argument():
    description = DiagnosticToolbox().describe()

    assert "configuration setting name" in description
    assert "request_concurrency_limit" in description
    assert "never a service name" in description
    assert "banking-api" in description
    assert "postgres" in description
    assert "Omit key to inspect all settings"


def test_inspect_configuration_preserves_version_history():
    expected_configuration = {
        "key": "request_concurrency_limit",
        "changeable": True,
        "active_value": 1,
        "active_version": 2,
        "history": [
            {
                "version": 1,
                "value": 10,
                "source": "initial",
            },
            {
                "version": 2,
                "value": 1,
                "source": "chaos_injection",
            },
        ],
    }

    received_arguments = {}

    def fake_inspect_configuration(key=None):
        received_arguments["key"] = key
        return expected_configuration

    toolbox = DiagnosticToolbox(
        monitoring={
            "inspect_configuration": fake_inspect_configuration,
        }
    )

    ok, output = toolbox.call(
        "inspect_configuration",
        {"key": "request_concurrency_limit"},
    )

    payload = json.loads(output)

    assert ok is True
    assert received_arguments["key"] == "request_concurrency_limit"
    assert payload["ok"] is True

    result = payload["result"]

    assert result["key"] == "request_concurrency_limit"
    assert result["active_value"] == 1
    assert result["active_version"] == 2
    assert result["history"][0]["version"] == 1
    assert result["history"][0]["value"] == 10
    assert result["history"][1]["version"] == 2
    assert result["history"][1]["value"] == 1
