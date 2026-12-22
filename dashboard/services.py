from dashboard import config
from dashboard.api_client import ApprovalApiClient
from dashboard.sample_data import SampleApprovalClient


def create_approval_client():
    """The real approval service in 'live' mode, otherwise sample data."""
    if config.mode() == "live":
        return ApprovalApiClient(config.approval_api_url())
    return SampleApprovalClient()


def get_infrastructure_status() -> dict:
    """Read service health through Member 3's safe monitoring interface."""
    from monitor.monitoring import check_all_services

    return check_all_services()


def get_monitoring_mode() -> str:
    """Return the active monitoring mode without changing approval mode."""
    from monitor.monitoring import is_real_mode

    return "real" if is_real_mode() else "mock"


def get_incidents(filters: dict | None = None) -> list[dict]:
    """Read incidents through Member 4's database interface."""
    from sentinel_database import list_incidents

    return list_incidents(filters)


def get_incident(incident_id: str) -> dict | None:
    """Read one incident through Member 4's database interface."""
    from sentinel_database import get_incident as db_get_incident

    return db_get_incident(incident_id)


def get_incident_agent_logs(incident_id: str) -> list[dict]:
    """Read agent activity for one incident."""
    from sentinel_database import list_agent_logs

    return list_agent_logs(incident_id)


def get_incident_recovery_logs(incident_id: str) -> list[dict]:
    """Read recovery activity for one incident."""
    from sentinel_database import list_recovery_logs

    return list_recovery_logs(incident_id)


def get_chaos_scenarios() -> dict:
    """Get safe scenario IDs and titles from Member 3's public interface."""
    from chaos.injector import list_scenarios

    return list_scenarios()


def get_chaos_status() -> dict:
    """Check whether a chaos run is currently active."""
    from chaos.injector import chaos_status

    return chaos_status()


def inject_chaos_failure(scenario_ids: list[str], run_id: str | None = None) -> dict:
    """Request a controlled failure injection through Member 3's interface."""
    from chaos.injector import inject_failure

    return inject_failure(scenario_ids, run_id)


def reset_chaos_failure(run_id: str | None = None) -> dict:
    """Reset an active failure through Member 3's interface."""
    from chaos.injector import reset_failure

    return reset_failure(run_id)
