import json
import threading
import time
import types

import pytest

from experiments.scripted_approver import (HttpApprovalPort, PortError, PythonApprovalPort,
                                           ScriptedApprover)

A1, A2, A3 = ("11111111-1111-1111-1111-11111111111%d" % i for i in (1, 2, 3))
I1, I2 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb2"


class FakePort:
    def __init__(self):
        self.items, self.calls, self.fail_decide, self.fail_list = [], [], 0, False

    def pending(self):
        if self.fail_list:
            raise PortError("URLError")
        return list(self.items)

    def decide(self, approval_id, decision, approver):
        self.calls.append((approval_id, decision, approver))
        if self.fail_decide:
            self.fail_decide -= 1
            return {"ok": False, "error_code": "NOT_PENDING"}
        self.items = [i for i in self.items if i["approval_id"] != approval_id]
        return {"ok": True}


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def make(port, mine=lambda i: i == I1, **kw):
    clock = Clock()
    return ScriptedApprover(port, mine, delay_seconds=5, clock=clock, **kw), clock


def item(approval_id, incident_id=I1):
    return {"approval_id": approval_id, "incident_id": incident_id}


def test_approves_only_after_the_fixed_delay():
    port = FakePort()
    port.items = [item(A1)]
    approver, clock = make(port)
    assert approver.step() == [] and port.calls == []
    clock.t = 4.9
    assert approver.step() == []
    clock.t = 5.0
    assert approver.step() == [A1]
    assert port.calls == [(A1, "APPROVED", "scripted_approver")]


def test_delay_counts_from_when_it_was_first_seen():
    port = FakePort()
    approver, clock = make(port)
    clock.t = 100
    port.items = [item(A1)]
    approver.step()
    clock.t = 104
    assert approver.step() == []
    clock.t = 105
    assert approver.step() == [A1]


def test_ignores_approvals_of_other_incidents():
    port = FakePort()
    port.items = [item(A1, I2)]
    approver, clock = make(port)
    approver.step()
    clock.t = 60
    assert approver.step() == [] and port.calls == []


def test_each_approval_is_decided_once():
    port = FakePort()
    port.items = [item(A1)]
    approver, clock = make(port)
    approver.step()
    clock.t = 10
    approver.step()
    port.items = [item(A1)]                      # the service still lists it
    approver.step()
    assert len(port.calls) == 1


def test_a_second_approval_for_the_same_incident_gets_the_same_delay():
    port = FakePort()
    port.items = [item(A1)]
    approver, clock = make(port)
    approver.step()
    clock.t = 5
    approver.step()
    port.items = [item(A2)]
    clock.t = 6
    approver.step()
    assert len(port.calls) == 1
    clock.t = 11
    assert approver.step() == [A2]


def test_limit_per_incident():
    port = FakePort()
    approver, clock = make(port, max_per_incident=1)
    port.items = [item(A1)]
    approver.step(); clock.t = 5; approver.step()
    port.items = [item(A2)]
    clock.t = 6; approver.step(); clock.t = 20
    assert approver.step() == [] and len(port.calls) == 1


def test_refused_decision_is_retried_then_given_up():
    port = FakePort()
    port.items = [item(A1)]
    port.fail_decide = 10
    approver, clock = make(port)
    approver.step()
    clock.t = 5
    for _ in range(6):
        approver.step()
    assert len(port.calls) == 3                  # 3 attempts, then no more
    assert any("NOT_PENDING" in e for e in approver.errors)
    assert approver.decisions == []


def test_one_refusal_then_success_is_recorded_once():
    port = FakePort()
    port.items = [item(A1)]
    port.fail_decide = 1
    approver, clock = make(port)
    approver.step(); clock.t = 5
    approver.step()
    assert approver.step() == [A1] and len(approver.decisions) == 1


def test_unreachable_service_is_recorded_not_raised():
    port = FakePort()
    port.fail_list = True
    approver, _ = make(port)
    assert approver.step() == [] and "could not list" in approver.errors[0]


def test_decision_is_always_approved_and_names_the_scripted_approver():
    port = FakePort()
    port.items = [item(A1)]
    approver, clock = make(port)
    approver.step(); clock.t = 5; approver.step()
    assert port.calls[0][1:] == ("APPROVED", "scripted_approver")


def test_background_thread_starts_and_stops():
    port = FakePort()
    port.items = [item(A1)]
    approver = ScriptedApprover(port, lambda i: True, delay_seconds=0.05, poll_seconds=0.01)
    approver.start()
    deadline = time.monotonic() + 5
    while not port.calls and time.monotonic() < deadline:
        time.sleep(0.01)
    approver.stop()
    assert port.calls and approver._thread is None


# ---------------------------------------------------------------- ports
class FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.parametrize("url", ["https://127.0.0.1:8001", "http://example.com", "http://10.0.0.2:8001", "ftp://127.0.0.1"])
def test_http_port_only_talks_to_this_machine(url):
    with pytest.raises(ValueError):
        HttpApprovalPort(url)


@pytest.mark.parametrize("payload", [[{"approval_id": A1}], {"approvals": [{"approval_id": A1}]},
                                     {"items": [{"approval_id": A1}]}])
def test_http_port_reads_common_list_shapes(payload):
    port = HttpApprovalPort("http://127.0.0.1:8001", opener=lambda req, timeout: FakeResponse(payload))
    assert port.pending() == [{"approval_id": A1}]


def test_http_port_decide_sends_the_documented_request():
    seen = []

    def opener(request, timeout):
        seen.append((request.method, request.full_url, json.loads(request.data)))
        return FakeResponse({"ok": True})

    HttpApprovalPort("http://127.0.0.1:8001/", opener=opener).decide(A1, "APPROVED", "scripted_approver")
    assert seen == [("POST", f"http://127.0.0.1:8001/approvals/{A1}/decision",
                     {"decision": "APPROVED", "approver": "scripted_approver"})]


def test_http_port_rejects_a_non_uuid_id_before_any_request():
    port = HttpApprovalPort("http://127.0.0.1:8001", opener=lambda *a, **k: pytest.fail("request sent"))
    with pytest.raises(PortError):
        port.decide("../../admin", "APPROVED", "x")


def test_http_port_network_errors_become_port_errors():
    import urllib.error

    def opener(request, timeout):
        raise urllib.error.URLError("down")
    with pytest.raises(PortError):
        HttpApprovalPort("http://127.0.0.1:8001", opener=opener).pending()


def test_python_port_wraps_exceptions():
    port = PythonApprovalPort(lambda: [{"approval_id": A1}], lambda a, d, who: 1 / 0)
    assert port.pending() == [{"approval_id": A1}]
    with pytest.raises(PortError):
        port.decide(A1, "APPROVED", "x")
