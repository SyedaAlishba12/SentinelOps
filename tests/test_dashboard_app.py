from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dashboard.api_client import ApiError

APP = str(Path(__file__).resolve().parent.parent / "dashboard" / "app.py")


@pytest.fixture(autouse=True)
def sample_mode(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "sample")


def open_page(name="Overview"):
    at = AppTest.from_file(APP, default_timeout=30).run()
    if name != "Overview":
        at.sidebar.radio[0].set_value(name).run()
    return at


def test_overview_page_shows_the_summary_numbers():
    at = open_page()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Services healthy"] == "3/4"
    assert metrics["Pending approvals"] == "3"


def test_sample_mode_is_clearly_labelled():
    at = open_page()
    assert any("Sample data mode" in w.value for w in at.sidebar.warning)


def test_approval_center_lists_pending_approvals_with_buttons():
    at = open_page("Approval Center")
    assert not at.exception
    assert [b.label for b in at.button] == ["Approve", "Reject"] * 3
    assert {m.label: m.value for m in at.metric}["Waiting for a decision"] == "3"


def test_approving_removes_it_from_pending_and_confirms():
    at = open_page("Approval Center")
    at.button[0].click().run()
    assert not at.exception
    assert any("approved" in s.value for s in at.success)
    assert {m.label: m.value for m in at.metric}["Waiting for a decision"] == "2"


def test_rejecting_works_and_uses_the_approver_name_from_the_sidebar():
    at = open_page("Approval Center")
    at.sidebar.text_input[0].set_value("ayesha").run()
    at.button[1].click().run()
    assert any("rejected" in s.value for s in at.success)
    history = at.session_state["client"].history()
    assert history[0].status == "REJECTED" and history[0].approver == "ayesha"


def test_a_409_is_shown_as_a_warning_with_the_services_message():
    at = open_page("Approval Center")

    class AlreadyDecided:
        def __init__(self, inner):
            self._inner = inner

        def pending(self):
            return self._inner.pending()

        def history(self):
            return self._inner.history()

        def decide(self, *args, **kwargs):
            raise ApiError(409, "Approval is no longer pending.")

    at.session_state["client"] = AlreadyDecided(at.session_state["client"])
    at.run()  # a full page run, so the page picks up the replaced client
    at.button[0].click().run()
    assert any("no longer pending" in w.value for w in at.warning)


def test_a_missing_approver_name_is_reported():
    at = open_page("Approval Center")
    at.sidebar.text_input[0].set_value("   ").run()
    at.button[0].click().run()
    assert any("approver" in e.value.lower() for e in at.error)


def test_unreachable_service_shows_an_error_instead_of_crashing(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "live")
    monkeypatch.setenv("APPROVAL_API_URL", "http://127.0.0.1:9")  # nothing listens here
    at = open_page("Approval Center")
    assert not at.exception
    assert any("Could not load pending approvals" in e.value for e in at.error)
    assert any("not reachable" in e.value for e in at.error)


def test_overview_survives_an_unreachable_approval_service(monkeypatch):
    monkeypatch.setenv("DASHBOARD_MODE", "live")
    monkeypatch.setenv("APPROVAL_API_URL", "http://127.0.0.1:9")
    at = open_page()
    assert not at.exception
    assert {m.label: m.value for m in at.metric}["Pending approvals"] == "?"


def test_history_tab_lists_earlier_decisions():
    at = open_page("Approval Center")
    assert not at.exception
    rows = at.dataframe[0].value
    assert set(rows["Status"]) == {"APPROVED", "REJECTED", "TIMED_OUT"}


def test_chaos_testing_page_renders():
    at = open_page("Chaos Testing")
    assert not at.exception
    assert any("Select scenario(s)" in item.label for item in at.multiselect)
    assert any(
        "Inject selected failure(s)" in item.label
        for item in at.button
    )
