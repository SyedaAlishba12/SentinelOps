import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st

from dashboard import config
from dashboard.services import create_approval_client
from dashboard.views import (
    activity,
    approvals,
    chaos,
    experiment_results,
    incidents,
    infrastructure,
    overview,
    recovery,
)


PAGES = [
    "Overview",
    "Approval Center",
    "Incident History",
    "Chaos Testing",
    "Agent Activity",
    "Infrastructure",
    "Recovery Reports",
    "Experiment Results",
]

st.set_page_config(
    page_title="SentinelOps",
    page_icon="ðŸ›¡ï¸",
    layout="wide",
)

if "client" not in st.session_state:
    st.session_state["client"] = create_approval_client()

client = st.session_state["client"]

st.sidebar.title("SentinelOps")
page = st.sidebar.radio("Navigate", PAGES)

approver = st.sidebar.text_input(
    "Approver name",
    value=config.default_approver(),
)

if config.mode() == "live":
    st.sidebar.caption(f"Approval service: {config.approval_api_url()}")
else:
    st.sidebar.warning(
        "Sample data mode: not connected to the approval service."
    )

if page == "Overview":
    overview.render(client)

elif page == "Approval Center":
    approvals.render(client, approver)

elif page == "Incident History":
    incidents.render()

elif page == "Chaos Testing":
    chaos.render()

elif page == "Agent Activity":
    activity.render()

elif page == "Infrastructure":
    infrastructure.render()

elif page == "Recovery Reports":
    recovery.render()

elif page == "Experiment Results":
    experiment_results.render()
