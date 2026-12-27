import pandas as pd
import streamlit as st

from contracts.enums import AlertType, IncidentStatus, ServiceName
from dashboard import services


def _display_value(value) -> str:
    """Convert enum values and other values into readable text."""
    return str(getattr(value, "value", value))


def _incident_rows(incidents: list[dict]) -> list[dict]:
    """Prepare incident records for the dashboard table."""
    rows = []

    for incident in incidents:
        if not isinstance(incident, dict):
            continue

        rows.append({
            "Incident ID": incident.get("incident_id", "—"),
            "Service": _display_value(incident.get("service", "—")),
            "Alert type": _display_value(incident.get("alert_type", "—")),
            "Severity": _display_value(incident.get("severity", "—")),
            "Status": _display_value(incident.get("status", "—")),
            "Description": incident.get("description", "—"),
            "Created at": incident.get("created_at", "—"),
            "Resolved at": incident.get("resolved_at") or "—",
        })

    return rows


def _show_incident_details(incident_id: str) -> None:
    """Display one incident and its agent/recovery history."""
    try:
        incident = services.get_incident(incident_id)
    except Exception as exc:
        st.error(
            f"Could not retrieve incident details: {type(exc).__name__}"
        )
        return

    if not incident:
        st.warning("The selected incident could not be found.")
        return

    st.subheader("Incident details")

    first, second = st.columns(2)

    with first:
        st.write(f"**Incident ID:** {incident.get('incident_id', '—')}")
        st.write(f"**Service:** {_display_value(incident.get('service', '—'))}")
        st.write(f"**Alert type:** {_display_value(incident.get('alert_type', '—'))}")
        st.write(f"**Severity:** {_display_value(incident.get('severity', '—'))}")

    with second:
        st.write(f"**Status:** {_display_value(incident.get('status', '—'))}")
        st.write(f"**Created:** {incident.get('created_at', '—')}")
        st.write(f"**Resolved:** {incident.get('resolved_at') or 'Not resolved'}")
        st.write(
            f"**Recent deployment:** "
            f"{incident.get('recent_deployment', False)}"
        )

    st.write("**Description**")
    st.write(incident.get("description") or "No description available.")

    with st.expander("Original alert data"):
        st.json(incident.get("alert") or {})

    st.divider()
    st.subheader("Agent activity")

    try:
        agent_logs = services.get_incident_agent_logs(incident_id)
    except Exception as exc:
        st.error(f"Could not retrieve agent logs: {type(exc).__name__}")
        agent_logs = []

    if agent_logs:
        agent_rows = [
            {
                "Agent": log.get("agent_name", "—"),
                "Response": str(log.get("response", "—")),
                "Evidence": ", ".join(
                    str(item) for item in (log.get("evidence") or [])
                ),
                "Timestamp": log.get("timestamp", "—"),
            }
            for log in agent_logs
        ]
        st.dataframe(
            pd.DataFrame(agent_rows),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No agent activity has been recorded for this incident.")

    st.divider()
    st.subheader("Recovery history")

    try:
        recovery_logs = services.get_incident_recovery_logs(incident_id)
    except Exception as exc:
        st.error(f"Could not retrieve recovery logs: {type(exc).__name__}")
        recovery_logs = []

    if recovery_logs:
        recovery_rows = [
            {
                "Action": log.get("executed_action", "—"),
                "Target": log.get("target", "—"),
                "Parameters": str(log.get("parameters") or {}),
                "Execution result": str(log.get("execution_result") or {}),
                "Health check": str(log.get("health_check_result") or {}),
                "Timestamp": log.get("recovery_timestamp", "—"),
            }
            for log in recovery_logs
        ]
        st.dataframe(
            pd.DataFrame(recovery_rows),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No recovery activity has been recorded for this incident.")


def render() -> None:
    st.header("Incident History")
    st.caption(
        "Read-only incident records, agent activity, and recovery history."
    )

    # Filters use the actual shared project enums.
    status_options = ["All"] + [item.value for item in IncidentStatus]
    service_options = ["All"] + [item.value for item in ServiceName]
    alert_options = ["All"] + [item.value for item in AlertType]

    first, second, third = st.columns(3)

    with first:
        selected_status = st.selectbox(
            "Filter by status",
            status_options,
            key="incident_status_filter",
        )

    with second:
        selected_service = st.selectbox(
            "Filter by service",
            service_options,
            key="incident_service_filter",
        )

    with third:
        selected_alert = st.selectbox(
            "Filter by alert type",
            alert_options,
            key="incident_alert_filter",
        )

    filters = {}

    if selected_status != "All":
        filters["status"] = selected_status

    if selected_service != "All":
        filters["service"] = selected_service

    if selected_alert != "All":
        filters["alert_type"] = selected_alert

    filters["limit"] = 100

    if st.button("Refresh incidents", key="refresh_incidents"):
        st.rerun()

    try:
        incidents = services.get_incidents(filters)
    except Exception as exc:
        st.error(
            f"Could not retrieve incidents: {type(exc).__name__}"
        )
        return

    if not isinstance(incidents, list):
        st.error("The incident database returned an invalid response.")
        return

    incidents = [
        item for item in incidents if isinstance(item, dict)
    ]

    st.subheader("Incident records")

    if not incidents:
        st.info("No incidents found for the selected filters.")
        return

    rows = _incident_rows(incidents)

    resolved_count = sum(
        1 for item in incidents
        if _display_value(item.get("status")) == IncidentStatus.RESOLVED.value
    )
    escalated_count = sum(
        1 for item in incidents
        if _display_value(item.get("status")) == IncidentStatus.ESCALATED.value
    )

    failed_count = sum(
        1 for item in incidents
        if _display_value(item.get("status")) == IncidentStatus.FAILED.value
    )

    active_count = (
        len(incidents) - resolved_count - escalated_count - failed_count
    )

    first_metric, second_metric, third_metric, fourth_metric = st.columns(4)
    first_metric.metric("Total incidents", len(incidents))
    second_metric.metric("Active workflows", active_count)
    third_metric.metric("Resolved", resolved_count)
    fourth_metric.metric("Escalated", escalated_count)

    st.dataframe(
        pd.DataFrame(rows),
        width="stretch",
        hide_index=True,
    )

    incident_options = [
        item["incident_id"]
        for item in incidents
        if item.get("incident_id")
    ]

    if not incident_options:
        st.warning("No valid incident IDs are available for selection.")
        return

    def incident_label(incident_id: str) -> str:
        match = next(
            (
                item for item in incidents
                if item.get("incident_id") == incident_id
            ),
            {},
        )
        service = _display_value(match.get("service", "Unknown"))
        alert = _display_value(match.get("alert_type", "Unknown"))
        status = _display_value(match.get("status", "Unknown"))
        return f"{service} | {alert} | {status} | {incident_id[:8]}"

    st.divider()
    st.subheader("Inspect an incident")

    selected_incident = st.selectbox(
        "Select incident",
        incident_options,
        format_func=incident_label,
        key="selected_incident",
    )

    if selected_incident:
        _show_incident_details(selected_incident)
