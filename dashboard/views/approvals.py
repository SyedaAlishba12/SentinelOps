import streamlit as st

from dashboard.api_client import ApiError, ApiUnavailable
from dashboard.models import format_countdown, format_time, seconds_remaining

RISK_ICON = {"high": "🔴", "low": "🟢"}
HISTORY_STATUSES = ["APPROVED", "REJECTED", "TIMED_OUT"]


def _flash(kind: str, text: str) -> None:
    st.session_state["flash"] = (kind, text)


def _show_flash() -> None:
    flash = st.session_state.pop("flash", None)
    if flash:
        getattr(st, flash[0])(flash[1])


def _submit(client, approval, decision: str, approver: str, note: str) -> None:
    try:
        client.decide(approval.approval_id, decision, approver, note)
    except ValueError as error:
        _flash("error", str(error))
    except ApiError as error:
        # 409: someone else decided, or the approval timed out, while this page was open
        _flash("warning" if error.status_code == 409 else "error", error.detail)
    except ApiUnavailable as error:
        _flash("error", str(error))
    else:
        verb = "approved" if decision == "APPROVED" else "rejected"
        _flash("success", f"You {verb} {approval.action} on {approval.target}.")
    st.rerun()


@st.fragment(run_every=5)
def _pending_panel(client, approver: str) -> None:
    try:
        items = client.pending()
    except (ApiError, ApiUnavailable) as error:
        st.error(f"Could not load pending approvals: {error}")
        return

    st.metric("Waiting for a decision", len(items))
    if not items:
        st.success("No approvals are waiting.")
        return

    for approval in items:
        remaining = seconds_remaining(approval)
        expired = remaining == 0
        with st.container(border=True):
            left, right = st.columns([3, 1])
            left.subheader(f"{RISK_ICON.get(approval.risk or '', '⚪')} {approval.action} → {approval.target}")
            right.metric("Time left", format_countdown(remaining))
            st.caption(
                f"Incident {approval.incident_id[:8]} · risk {approval.risk or 'unknown'} · "
                f"requested {format_time(approval.requested_at)}"
            )
            st.markdown(f"**Why:** {approval.reason or 'No reason was given.'}")
            if approval.expected_side_effects:
                st.markdown("**Expected side effects**")
                for effect in approval.expected_side_effects:
                    st.markdown(f"- {effect}")
            if approval.parameters:
                st.json(approval.parameters)

            note = st.text_input("Note (optional)", key=f"note-{approval.approval_id}")
            approve_col, reject_col, _ = st.columns([1, 1, 4])
            if approve_col.button("Approve", key=f"approve-{approval.approval_id}", type="primary", disabled=expired):
                _submit(client, approval, "APPROVED", approver, note)
            if reject_col.button("Reject", key=f"reject-{approval.approval_id}", disabled=expired):
                _submit(client, approval, "REJECTED", approver, note)
            if expired:
                st.caption("This approval has expired. No action will run.")


def _history_panel(client) -> None:
    try:
        records = client.history()
    except (ApiError, ApiUnavailable) as error:
        st.error(f"Could not load approval history: {error}")
        return
    chosen = st.multiselect("Show", HISTORY_STATUSES, default=HISTORY_STATUSES)
    rows = [
        {
            "Status": r.status,
            "Action": r.action,
            "Target": r.target,
            "Risk": r.risk or "-",
            "Approver": r.approver or "-",
            "Decided": format_time(r.decided_at),
            "Note": r.decision_reason or "-",
            "Incident": r.incident_id[:8],
        }
        for r in records
        if r.status in chosen
    ]
    if rows:
        st.dataframe(rows, width="stretch", hide_index=True)
    else:
        st.info("No approval records to show.")


def render(client, approver: str) -> None:
    st.header("Approval Center")
    _show_flash()
    pending_tab, history_tab = st.tabs(["Pending", "History"])
    with pending_tab:
        _pending_panel(client, approver)
    with history_tab:
        _history_panel(client)