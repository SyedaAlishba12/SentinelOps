import sys
from pathlib import Path

# Lets "streamlit run dashboard/app.py" find the dashboard package from the repo root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402

from dashboard import config  # noqa: E402
from dashboard.services import create_approval_client  # noqa: E402
from dashboard.views import approvals, overview  # noqa: E402

PAGES = [
    "Overview",
    "Approval Center",
    "Incident History",
    "Chaos Testing",
    "Agent Activity",
    "Infrastructure",
    "Reports",
]

st.set_page_config(page_title="SentinelOps", page_icon="🛡️", layout="wide")

if "client" not in st.session_state:
    st.session_state["client"] = create_approval_client()
client = st.session_state["client"]

st.sidebar.title("SentinelOps")
page = st.sidebar.radio("Navigate", PAGES)
approver = st.sidebar.text_input("Approver name", value=config.default_approver())

if config.mode() == "live":
    st.sidebar.caption(f"Approval service: {config.approval_api_url()}")
else:
    st.sidebar.warning("Sample data mode: not connected to the approval service.")

if page == "Overview":
    overview.render(client)
elif page == "Approval Center":
    approvals.render(client, approver)
else:
    st.header(page)
    st.info("This page is planned and will be built after the Overview and Approval Center.")