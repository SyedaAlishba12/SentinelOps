import pandas as pd
import streamlit as st

from dashboard.services import get_infrastructure_status, get_monitoring_mode


def _service_rows(services: dict) -> list[dict]:
    rows = []

    for name, result in services.items():
        if not isinstance(result, dict):
            continue

        healthy = result.get("healthy")
        status = result.get("status", "unknown")

        rows.append({
            "Service": name,
            "Health": (
                "Healthy" if healthy is True
                else "Unhealthy" if healthy is False
                else "Unknown"
            ),
            "Status": str(status).replace("_", " ").title(),
            "Check level": result.get("check_level", "—"),
            "Details": (
                f"HTTP {result['http_status']}"
                if result.get("http_status") is not None
                else f"{result['error']}"
                if result.get("error")
                else "—"
            ),
        })

    return rows


def render() -> None:
    st.header("Infrastructure")
    st.caption("Read-only health monitoring for SentinelOps services.")

    mode = get_monitoring_mode()
    if mode == "mock":
        st.info(
            "Mock monitoring mode is active. "
            "Service states are simulated, not read from Docker."
        )
    else:
        st.success("Real monitoring mode is active.")

    if st.button("Refresh infrastructure status", key="refresh_infrastructure"):
        st.rerun()

    try:
        data = get_infrastructure_status()
    except Exception as exc:
        st.error(f"Could not retrieve infrastructure status: {type(exc).__name__}")
        return

    if not isinstance(data, dict):
        st.error("Monitoring returned an invalid response.")
        return

    if data.get("ok") is not True:
        st.error(
            f"Monitoring error: {data.get('message', 'Unknown monitoring error')}"
        )
        return

    services = data.get("services")
    if not isinstance(services, dict) or not services:
        st.warning("No service health information is currently available.")
        return

    rows = _service_rows(services)

    if not rows:
        st.warning("Monitoring did not return any valid service records.")
        return

    healthy_count = sum(1 for row in rows if row["Health"] == "Healthy")
    unhealthy_count = sum(1 for row in rows if row["Health"] == "Unhealthy")
    unknown_count = len(rows) - healthy_count - unhealthy_count

    first, second, third, fourth = st.columns(4)
    first.metric("Total services", len(rows))
    second.metric("Healthy", healthy_count)
    third.metric("Unhealthy", unhealthy_count)
    fourth.metric("Unknown", unknown_count)

    st.subheader("Service health")
    st.dataframe(
        pd.DataFrame(rows),
        width="stretch",
        hide_index=True,
    )

    st.subheader("Health check details")

    for name, result in services.items():
        if not isinstance(result, dict):
            continue

        healthy = result.get("healthy")
        label = "Healthy" if healthy is True else (
            "Unhealthy" if healthy is False else "Unknown"
        )

        with st.expander(f"{name} — {label}"):
            st.write(f"**Status:** {result.get('status', 'Unknown')}")
            st.write(f"**Check level:** {result.get('check_level', 'Not provided')}")

            for field in (
                "http_status",
                "latency_ms",
                "query_ms",
                "roundtrip_ms",
                "test_transfer",
                "transfer_status",
                "container_status",
                "docker_health",
                "error",
            ):
                value = result.get(field)
                if value is not None:
                    st.write(f"**{field.replace('_', ' ').title()}:** {value}")

            if result.get("checked_at"):
                st.caption(f"Checked at: {result['checked_at']}")

    if data.get("checked_at"):
        st.caption(f"Overall check time: {data['checked_at']}")

    if data.get("all_healthy") is True:
        st.success("All monitored services are healthy.")
    elif data.get("all_healthy") is False:
        st.warning("One or more monitored services need attention.")
