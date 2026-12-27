from agents.diagnostic_tools import DiagnosticToolbox


def test_inspect_configuration_description_explains_key_argument():
    description = DiagnosticToolbox().describe()

    assert "configuration setting name" in description
    assert "request_concurrency_limit" in description
    assert "never a service name" in description
    assert "banking-api" in description
    assert "postgres" in description
    assert "Omit key to inspect all settings" in description
