import streamlit as st

from dashboard.api_client import ApiError, ApiUnavailable
from dashboard.models import format_time
from dashboard.sample_data import sample_overview

STATUS_ICON = {"healthy": "🟢", "degraded": "🟠", "down": "🔴"}


def render(client) -> None:
    st.header("Overview")
    st.caption("Service health and incidents are sample data until Members 3 and 4 provide the real interfaces.")
    data = sample_overview()
    services = data["services"]

    try:
        pending = str(len(client.pending()))
    except (ApiError, ApiUnavailable):
        pending = "?"

    healthy = sum(1 for s in services if s["status"] == "healthy")
    first, second, third, fourth = st.columns(4)
    first.metric("Services healthy", f"{healthy}/{len(services)}")
    second.metric("Active incidents", len(data["active_incidents"]))
    third.metric("Pending approvals", pending)
    fourth.metric("Recent recoveries", len(data["recent_recoveries"]))

    st.subheader("System health")
    for column, service in zip(st.columns(len(services)), services):
        with column.container(border=True):
            st.markdown(f"{STATUS_ICON.get(service['status'], '⚪')} **{service['name']}**")
            st.caption(f"{service['status'].title()} · {service['detail']}")

    st.subheader("Active incidents")
    if data["active_incidents"]:
        st.dataframe(
            [
                {
                    "Incident": i["incident"], "Service": i["service"], "Symptom": i["symptom"],
                    "Status": i["status"], "Opened": format_time(i["opened"]),
                }
                for i in data["active_incidents"]
            ],
            width="stretch", hide_index=True,
        )
    else:
        st.success("No active incidents.")

    st.subheader("Recent recoveries")
    st.dataframe(
        [
            {
                "Incident": r["incident"], "Service": r["service"], "Action": r["action"],
                "Outcome": r["outcome"], "Closed": format_time(r["closed"]),
            }
            for r in data["recent_recoveries"]
        ],
        width="stretch", hide_index=True,
    )