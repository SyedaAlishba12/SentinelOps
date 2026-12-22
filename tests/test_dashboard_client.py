import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from dashboard.api_client import ApiError, ApiUnavailable, ApprovalApiClient
from dashboard.models import ApprovalView, format_countdown, seconds_remaining
from dashboard.sample_data import SampleApprovalClient

EXAMPLE = {
    "approval_id": "11111111-1111-1111-1111-111111111111",
    "incident_id": "22222222-2222-2222-2222-222222222222",
    "action": "restart_container",
    "target": "payment-worker",
    "parameters": {},
    "reason": "Payment worker is unresponsive.",
    "expected_side_effects": ["Temporary interruption of payment processing"],
    "risk": "high",
    "status": "PENDING",
    "requested_at": "2026-12-20T12:00:00Z",
    "expires_at": "2026-12-20T12:05:00Z",
    "approver": None,
    "decided_at": None,
    "decision_reason": None,
}


def client_for(handler):
    return ApprovalApiClient("http://approvals.test", transport=httpx.MockTransport(handler))


# ---------- the approval record ----------

def test_contract_example_is_understood():
    a = ApprovalView.model_validate(EXAMPLE)
    assert a.action == "restart_container" and a.target == "payment-worker"
    assert a.expires_at == datetime(2026, 12, 20, 12, 5, tzinfo=timezone.utc)
    assert a.approver is None and a.decision_reason is None


def test_missing_optional_fields_and_extra_fields_are_fine():
    a = ApprovalView.model_validate(
        {"approval_id": "a", "incident_id": "i", "action": "x", "target": "y", "status": "APPROVED", "surprise": 1}
    )
    assert a.expected_side_effects == [] and a.parameters == {} and a.reason is None


def test_naive_timestamps_are_treated_as_utc():
    a = ApprovalView.model_validate({**EXAMPLE, "requested_at": "2026-12-20T12:00:00"})
    assert a.requested_at.tzinfo is not None


def test_countdown_helpers():
    a = ApprovalView.model_validate(EXAMPLE)
    start = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    assert seconds_remaining(a, start + timedelta(seconds=90)) == 210
    assert seconds_remaining(a, start + timedelta(minutes=9)) == 0
    assert seconds_remaining(a.model_copy(update={"status": "APPROVED"}), start) is None
    assert format_countdown(210) == "3m 30s" and format_countdown(0) == "expired" and format_countdown(None) == "-"


# ---------- the HTTP client ----------

def test_lists_are_read_from_the_documented_endpoints():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json=[EXAMPLE])

    c = client_for(handler)
    assert len(c.pending()) == 1 and len(c.history()) == 1
    assert seen == ["/approvals/pending", "/approvals/history"]


def test_get_one_approval_and_unknown_id():
    def handler(request):
        if request.url.path.endswith(EXAMPLE["approval_id"]):
            return httpx.Response(200, json=EXAMPLE)
        return httpx.Response(404, json={"detail": "Approval not found."})

    c = client_for(handler)
    assert c.get(EXAMPLE["approval_id"]).target == "payment-worker"
    with pytest.raises(ApiError) as error:
        c.get("missing")
    assert error.value.status_code == 404 and error.value.detail == "Approval not found."


def test_decision_is_posted_with_the_documented_body():
    captured = {}

    def handler(request):
        captured["method"], captured["path"] = request.method, request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={**EXAMPLE, "status": "APPROVED", "approver": "admin"})

    result = client_for(handler).decide(EXAMPLE["approval_id"], "APPROVED", " admin ", " Looks safe. ")
    assert captured["method"] == "POST"
    assert captured["path"] == f"/approvals/{EXAMPLE['approval_id']}/decision"
    assert captured["body"] == {"decision": "APPROVED", "approver": "admin", "decision_reason": "Looks safe."}
    assert result.status == "APPROVED"


def test_blank_decision_reason_is_left_out():
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=EXAMPLE)

    client_for(handler).decide("x", "REJECTED", "admin", "   ")
    assert captured["body"] == {"decision": "REJECTED", "approver": "admin"}


@pytest.mark.parametrize("decision", ["TIMED_OUT", "PENDING", "approved", ""])
def test_the_dashboard_can_only_approve_or_reject(decision):
    def handler(request):
        raise AssertionError("nothing should be sent")

    with pytest.raises(ValueError):
        client_for(handler).decide("x", decision, "admin")


def test_an_approver_name_is_required():
    with pytest.raises(ValueError):
        client_for(lambda request: httpx.Response(200, json=EXAMPLE)).decide("x", "APPROVED", "  ")


def test_409_carries_the_services_message():
    c = client_for(lambda request: httpx.Response(409, json={"detail": "Approval is no longer pending."}))
    with pytest.raises(ApiError) as error:
        c.decide("x", "APPROVED", "admin")
    assert error.value.status_code == 409 and error.value.detail == "Approval is no longer pending."


def test_validation_error_lists_are_turned_into_text():
    c = client_for(lambda request: httpx.Response(422, json={"detail": [{"msg": "bad"}]}))
    with pytest.raises(ApiError) as error:
        c.pending()
    assert error.value.status_code == 422 and "bad" in error.value.detail


def test_unreachable_service():
    def handler(request):
        raise httpx.ConnectError("refused")

    c = client_for(handler)
    with pytest.raises(ApiUnavailable):
        c.pending()
    assert c.health() is False


def test_unexpected_formats_are_reported_not_crashed_on():
    with pytest.raises(ApiError) as error:
        client_for(lambda request: httpx.Response(200, json={"not": "a list"})).pending()
    assert error.value.status_code == 502
    with pytest.raises(ApiError):
        client_for(lambda request: httpx.Response(200, json=[{"approval_id": "only"}])).pending()
    with pytest.raises(ApiError):
        client_for(lambda request: httpx.Response(200, content=b"<html>")).pending()


def test_health_check():
    assert client_for(lambda request: httpx.Response(200, json={"status": "ok"})).health() is True


# ---------- the sample data client behaves like the real service ----------

def test_sample_data_has_pending_and_history_records():
    s = SampleApprovalClient()
    assert len(s.pending()) == 3
    assert {r.status for r in s.history()} == {"APPROVED", "REJECTED", "TIMED_OUT"}
    assert all(r.status == "PENDING" for r in s.pending())


def test_sample_approve_moves_the_record_to_history():
    s = SampleApprovalClient()
    target = s.pending()[0]
    done = s.decide(target.approval_id, "APPROVED", "admin", "ok")
    assert done.status == "APPROVED" and done.approver == "admin" and done.decision_reason == "ok"
    assert done.decided_at is not None
    assert target.approval_id not in [r.approval_id for r in s.pending()]
    assert s.history()[0].approval_id == target.approval_id


def test_sample_deciding_twice_is_a_409():
    s = SampleApprovalClient()
    target = s.pending()[0]
    s.decide(target.approval_id, "REJECTED", "admin")
    with pytest.raises(ApiError) as error:
        s.decide(target.approval_id, "APPROVED", "admin")
    assert error.value.status_code == 409


def test_sample_unknown_id_is_a_404_and_bad_input_is_a_400():
    s = SampleApprovalClient()
    with pytest.raises(ApiError) as e1:
        s.get("nope")
    assert e1.value.status_code == 404
    with pytest.raises(ApiError) as e2:
        s.decide(s.pending()[0].approval_id, "TIMED_OUT", "admin")
    assert e2.value.status_code == 400
    with pytest.raises(ApiError) as e3:
        s.decide(s.pending()[0].approval_id, "APPROVED", " ")
    assert e3.value.status_code == 400


def test_sample_approvals_time_out_and_can_no_longer_be_decided():
    clock = {"now": datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)}
    s = SampleApprovalClient(now=lambda: clock["now"])
    target = s.pending()[0]
    clock["now"] += timedelta(minutes=10)
    assert s.pending() == []
    assert s.get(target.approval_id).status == "TIMED_OUT"
    with pytest.raises(ApiError) as error:
        s.decide(target.approval_id, "APPROVED", "admin")
    assert error.value.status_code == 409