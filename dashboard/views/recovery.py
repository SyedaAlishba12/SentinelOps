
import pandas as pd
import streamlit as st

from dashboard import services


def _load_incidents() -> list[dict] | None:
    try:
        incidents = services.get_incidents({"limit": 100})
    except Exception as exc:
        st.error(f"Could not retrieve incidents: {type(exc).__name__}")
        return None

    if not isinstance(incidents, list):
        st.error("The incident database returned an invalid response.")
        return None

    return [
        item for item in incidents
        if isinstance(item, dict) and item.get("incident_id")
    ]


def render() -> None:
    st.header("Recovery Reports")
    st.caption(
        "Read-only records of executed recovery actions and "
        "their verification results."
    )

    incidents = _load_incidents()

    if incidents is None:
        return

    if not incidents:
        st.info("No incidents are available to inspect.")
        return

    incident_ids = [item["incident_id"] for item in incidents]
    labels = {
        item["incident_id"]: (
            f"{item.get('service', 'Unknown')} | "
            f"{item.get('alert_type', 'Unknown')} | "
            f"{item['incident_id'][:8]}"
        )
        for item in incidents
    }

    selected_id = st.selectbox(
        "Select incident",
        incident_ids,
        format_func=lambda value: labels.get(value, value),
        key="recovery_report_incident",
    )

    st.caption(f"Incident ID: {selected_id}")

    try:
        logs = services.get_incident_recovery_logs(selected_id)
    except Exception as exc:
        st.error(f"Could not retrieve recovery reports: {type(exc).__name__}")
        return

    if not isinstance(logs, list):
        st.error("The recovery service returned an invalid response.")
        return

    logs = [item for item in logs if isinstance(item, dict)]

    if not logs:
        st.info("No recovery activity has been recorded for this incident.")
        return

    successful = sum(
        1
        for log in logs
        if isinstance(log.get("execution_result"), dict)
        and log["execution_result"].get("success") is True
        and isinstance(log.get("health_check_result"), dict)
        and log["health_check_result"].get("healthy") is True
    )

    first, second = st.columns(2)
    first.metric("Recovery actions", len(logs))
    second.metric("Successful recoveries", successful)

    st.subheader("Recovery execution history")

    rows = [
        {
            "Action": log.get("executed_action") or "-",
            "Target": log.get("target") or "-",
            "Parameters": str(log.get("parameters") or {}),
            "Execution result": str(log.get("execution_result") or {}),
            "Health check": str(log.get("health_check_result") or {}),
            "Timestamp": log.get("recovery_timestamp") or "-",
        }
        for log in logs
    ]

    st.dataframe(
        pd.DataFrame(rows),
        width="stretch",
        hide_index=True,
    )
