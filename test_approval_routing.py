
from contracts.enums import IncidentStatus
from supervisor.nodes import route_after_policy

# Test 1: Low-risk action goes to executor.
state = {"status": IncidentStatus.RECOVERING}
assert route_after_policy(state) == "execute"

# Test 2: High-risk action goes to human approval.
state = {"status": IncidentStatus.PENDING_APPROVAL}
assert route_after_policy(state) == "request_approval"

# Test 3: Failed policy check stops the workflow.
state = {"status": IncidentStatus.FAILED}
assert route_after_policy(state) == "stop"

print("All approval routing tests passed!")
