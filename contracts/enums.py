
from enum import Enum


class ServiceName(str, Enum):
    BANKING_API = "banking-api"
    POSTGRES = "postgres"
    REDIS = "redis"
    PAYMENT_WORKER = "payment-worker"


class AlertType(str, Enum):
    SERVICE_DOWN = "SERVICE_DOWN"
    HIGH_CPU = "HIGH_CPU"
    HIGH_MEMORY = "HIGH_MEMORY"
    HIGH_LATENCY = "HIGH_LATENCY"
    ERROR_RATE_HIGH = "ERROR_RATE_HIGH"
    HEALTH_CHECK_FAILING = "HEALTH_CHECK_FAILING"


class RootCause(str, Enum):
    API_STOPPED = "API_STOPPED"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    REDIS_UNAVAILABLE = "REDIS_UNAVAILABLE"
    WORKER_STOPPED = "WORKER_STOPPED"
    HIGH_CPU = "HIGH_CPU"
    MEMORY_LEAK = "MEMORY_LEAK"
    BAD_DEPLOYMENT = "BAD_DEPLOYMENT"
    SLOW_DATABASE_QUERY = "SLOW_DATABASE_QUERY"
    WRONG_CONFIGURATION = "WRONG_CONFIGURATION"
    UNKNOWN = "UNKNOWN"


class RecoveryAction(str, Enum):
    RESTART_CONTAINER = "restart_container"
    ROLLBACK_DEPLOYMENT = "rollback_deployment"
    UPDATE_APPROVED_CONFIG = "update_approved_config"


class DiagnosticTool(str, Enum):
    GET_SERVICE_LOGS = "get_service_logs"
    FETCH_METRICS = "fetch_metrics"
    INSPECT_CONTAINER = "inspect_container"
    INSPECT_CONFIGURATION = "inspect_configuration"
    RUN_HEALTH_CHECK = "run_health_check"
    SEARCH_RUNBOOK = "search_runbook"
    SEARCH_PAST_INCIDENTS = "search_past_incidents"


class IncidentStatus(str, Enum):
    DETECTED = "DETECTED"
    INVESTIGATING = "INVESTIGATING"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    RECOVERING = "RECOVERING"
    RESOLVED = "RESOLVED"
    FAILED = "FAILED"
    ESCALATED = "ESCALATED"


class ApprovalDecision(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    TIMED_OUT = "TIMED_OUT"
