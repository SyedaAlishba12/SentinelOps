import httpx
from pydantic import ValidationError

from dashboard.models import ApprovalView

ALLOWED_DECISIONS = ("APPROVED", "REJECTED")  # the dashboard can never submit TIMED_OUT


class ApiError(Exception):
    """The approval service answered with an error (404, 409, ...)."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class ApiUnavailable(Exception):
    """The approval service could not be reached."""


class ApprovalApiClient:
    """Talks to Member 1's approval service over HTTP. It never executes actions."""

    def __init__(self, base_url: str, timeout: float = 5.0, transport=None):
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def _request(self, method: str, path: str, json: dict | None = None):
        try:
            response = self._http.request(method, path, json=json)
        except httpx.HTTPError as error:
            raise ApiUnavailable("The approval service is not reachable") from error
        if response.status_code >= 400:
            raise ApiError(response.status_code, self._detail(response))
        try:
            return response.json()
        except ValueError as error:
            raise ApiError(502, "The approval service sent an unreadable response") from error

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        try:
            detail = response.json().get("detail", response.text)
        except (ValueError, AttributeError):
            return response.text or f"HTTP {response.status_code}"
        return detail if isinstance(detail, str) else str(detail)

    @staticmethod
    def _parse(item) -> ApprovalView:
        try:
            return ApprovalView.model_validate(item)
        except ValidationError as error:
            raise ApiError(502, "The approval service sent an unexpected format") from error

    def _list(self, path: str) -> list[ApprovalView]:
        data = self._request("GET", path)
        if not isinstance(data, list):
            raise ApiError(502, "The approval service sent an unexpected format")
        return [self._parse(item) for item in data]

    def health(self) -> bool:
        try:
            self._request("GET", "/health")
            return True
        except (ApiError, ApiUnavailable):
            return False

    def pending(self) -> list[ApprovalView]:
        return self._list("/approvals/pending")

    def history(self) -> list[ApprovalView]:
        return self._list("/approvals/history")

    def get(self, approval_id: str) -> ApprovalView:
        return self._parse(self._request("GET", f"/approvals/{approval_id}"))

    def decide(
        self, approval_id: str, decision: str, approver: str, decision_reason: str | None = None
    ) -> ApprovalView:
        if decision not in ALLOWED_DECISIONS:
            raise ValueError("Decision must be APPROVED or REJECTED")
        if not approver.strip():
            raise ValueError("An approver name is required")
        body = {"decision": decision, "approver": approver.strip()}
        if decision_reason and decision_reason.strip():
            body["decision_reason"] = decision_reason.strip()
        return self._parse(self._request("POST", f"/approvals/{approval_id}/decision", json=body))