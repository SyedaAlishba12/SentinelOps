from dashboard import config
from dashboard.api_client import ApprovalApiClient
from dashboard.sample_data import SampleApprovalClient


def create_approval_client():
    """The real approval service in 'live' mode, otherwise the built-in sample data."""
    if config.mode() == "live":
        return ApprovalApiClient(config.approval_api_url())
    return SampleApprovalClient()