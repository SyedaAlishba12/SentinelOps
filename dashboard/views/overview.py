
import streamlit as st

from dashboard import config, services
from dashboard.api_client import ApiError, ApiUnavailable
from dashboard.sample_data import sample_overview


STATUS_ICON = {
    "healthy": "🟢",
    "degraded": "🟡",
    "down": "🔴",
    "unknown": "⚪",
}

TERMINAL_INCIDENT_STATUSES = {"RESOLVED", "FAILED", "ESCALATED"}
RECENT_RECOVERY_LIMIT = 5


def _load_live_services() -> list[dict] | None:
    """Load service health through Member 3's monitoring interface."""
    try:
        data = services.get_infrastructure_status()
    except Exception as exc:
        st.error(
            f"Could not retrieve service health: {type(exc).__name__}"
        )
        return None

    if not isinstance(data, dict) or data.get("ok") is not True:
        message = (
            data.get("message", "Monitoring returned an invalid response.")
            if isinstance(data, dict)
            else "Monitoring returned an invalid response."
        )
        st.error(f"Service monitoring unavailable: {message}")
        return None

    service_data = data.get("services")

    if not isinstance(service_data, dict) or not service_data:
        st.warning("No service health information is currently available.")
        return None

    rows = []

    for name, result in service_data.items():
        if not isinstance(result, dict):
            continue

        healthy = result.get("healthy")

        if healthy is True:
            status = "healthy"
        elif healthy is False:
            status = "down"
        else:
            status = "unknown"

        detail = result.get("error") or result.get("status") or "No details"

        rows.append({
            "name": name,
            "status": status,
            "detail": str(detail),
        })

    if not rows:
        st.warning("Monitoring did not return any valid service records.")
        return None

    return rows


def _load_live_incidents() -> list[dict] | None:
    """Load incidents through Member 4's existing database interface."""
    try:
        incidents = services.get_incidents({"limit": 100})
    except Exception as exc:
        st.error(
            f"Could not retrieve incidents: {type(exc).__name__}"
        )
        return None

    if not isinstance(incidents, list):
        st.error("The incident database returned an invalid response.")
        return None

    return [
        item
        for item in incidents
        if isinstance(item, dict) and item.get("incident_id")
    ]


def _active_incidents(incidents: list[dict]) -> list[dict]:
    """Exclude incidents that have reached a terminal status."""
    return [
        item
        for item in incidents
        if str(item.get("status", "")).upper()
        not in TERMINAL_INCIDENT_STATUSES
    ]


def _load_recent_recoveries(incidents: list[dict]) -> list[dict] | None:
    """Collect and sort recovery records belonging to stored incidents."""
    recoveries = []
    failed_incident_ids = []

    for incident in incidents:
        incident_id = incident.get("incident_id")

        try:
            logs = services.get_incident_recovery_logs(incident_id)
        except Exception:
            failed_incident_ids.append(incident_id)
            continue

        if not isinstance(logs, list):
            failed_incident_ids.append(incident_id)
            continue

        for log in logs:
            if not isinstance(log, dict):
                continue

            execution = log.get("execution_result")
            health = log.get("health_check_result")

            execution_ok = (
                isinstance(execution, dict)
                and execution.get("success") is True
            )
            health_ok = (
                isinstance(health, dict)
                and health.get("healthy") is True
            )

            if execution_ok and health_ok:
                outcome = "RESOLVED"
            elif (
                isinstance(execution, dict)
                and execution.get("success") is False
            ) or (
                isinstance(health, dict)
                and health.get("healthy") is False
            ):
                outcome = "FAILED"
            else:
                outcome = "INCOMPLETE"

            recoveries.append({
                "incident": incident_id,
                "service": log.get("target") or incident.get("service", "Unknown"),
                "action": log.get("executed_action", "Unknown"),
                "outcome": outcome,
                "closed": log.get("recovery_timestamp") or "-",
            })

    if failed_incident_ids:
        st.warning(
            "Some recovery records could not be retrieved. "
            "The displayed recovery list may be incomplete."
        )

    recoveries.sort(
        key=lambda item: str(item["closed"]),
        reverse=True,
    )

    return recoveries[:RECENT_RECOVERY_LIMIT]


def _render_summary(
    services_data: list[dict] | None,
    incidents: list[dict] | None,
    recoveries: list[dict] | None,
    client,
) -> None:
    """Render the common Overview metrics and data sections."""
    try:
        pending_records = client.pending()
        pending = (
            str(len(pending_records))
            if isinstance(pending_records, list)
            else "?"
        )
    except (ApiError, ApiUnavailable):
        pending = "?"

    healthy = (
        sum(1 for item in services_data if item["status"] == "healthy")
        if services_data is not None
        else None
    )

    service_count = len(services_data) if services_data is not None else None

    first, second, third, fourth = st.columns(4)

    first.metric(
        "Services healthy",
        f"{healthy}/{service_count}"
        if services_data is not None
        else "?",
    )
    second.metric(
        "Active incidents",
        len(incidents)
        if incidents is not None
        else "?",
    )
    third.metric("Pending approvals", pending)
    fourth.metric(
        "Recent recoveries",
        len(recoveries)
        if recoveries is not None
        else "?",
    )

    st.subheader("System health")

    if services_data is None:
        st.info("Service health is unavailable.")
    else:
        for column, service in zip(
            st.columns(len(services_data)),
            services_data,
        ):
            with column.container(border=True):
                status = service["status"]
                icon = STATUS_ICON.get(status, STATUS_ICON["unknown"])

                st.markdown(
                    f"{icon} **{service['name']}**"
                )
                st.caption(
                    f"{status.title()} · {service['detail']}"
                )

    st.subheader("Active incidents")

    if incidents is None:
        st.info("Incident information is unavailable.")
    elif incidents:
        rows = [
            {
                "Incident": item["incident_id"],
                "Service": item.get("service", "-"),
                "Symptom": item.get("alert_type", "-"),
                "Status": item.get("status", "-"),
                "Opened": item.get("created_at", "-"),
            }
            for item in incidents
        ]

        st.dataframe(
            rows,
            width="stretch",
            hide_index=True,
        )
    else:
        st.success("No active incidents.")

    st.subheader("Recent recoveries")

    if recoveries is None:
        st.info("Recovery information is unavailable.")
    elif recoveries:
        st.dataframe(
            recoveries,
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No recovery activity has been recorded.")


def render(client) -> None:
    st.header("Overview")

    if config.mode() != "live":
        st.caption(
            "Sample data mode: Overview records are simulated."
        )
        data = sample_overview()

        _render_summary(
            services_data=data["services"],
            incidents=data["active_incidents"],
            recoveries=data["recent_recoveries"],
            client=client,
        )
        return

    try:
        monitoring_mode = services.get_monitoring_mode()
        st.caption(
            f"Live dashboard mode · Monitoring mode: {monitoring_mode}"
        )
    except Exception:
        st.caption("Live dashboard mode · Monitoring mode unavailable")

    service_data = _load_live_services()

    all_incidents = _load_live_incidents()

    if all_incidents is None:
        active = None
        recoveries = None
    else:
        active = _active_incidents(all_incidents)
        recoveries = _load_recent_recoveries(all_incidents)

    _render_summary(
        services_data=service_data,
        incidents=active,
        recoveries=recoveries,
        client=client,
    )
