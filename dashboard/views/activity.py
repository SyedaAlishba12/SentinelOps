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
    st.header("Agent Activity")
    st.caption(
        "Read-only activity records showing how SentinelOps agents "
        "investigated incidents."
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
        key="agent_activity_incident",
    )

    st.caption(f"Incident ID: {selected_id}")

    try:
        logs = services.get_incident_agent_logs(selected_id)
    except Exception as exc:
        st.error(f"Could not retrieve agent activity: {type(exc).__name__}")
        return

    if not isinstance(logs, list):
        st.error("The agent activity service returned an invalid response.")
        return

    logs = [item for item in logs if isinstance(item, dict)]

    if not logs:
        st.info("No agent activity has been recorded for this incident.")
        return

    st.metric("Recorded agent activities", len(logs))
    st.subheader("Agent execution history")

    rows = [
        {
            "Agent": log.get("agent_name") or "-",
            "Response": str(log.get("response") or "-"),
            "Evidence": ", ".join(
                str(item) for item in (log.get("evidence") or [])
            ),
            "Timestamp": log.get("timestamp") or "-",
        }
        for log in logs
    ]

    st.dataframe(
        pd.DataFrame(rows),
        width="stretch",
        hide_index=True,
    )
