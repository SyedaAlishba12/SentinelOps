from banking.fault_hooks.state import hooks_enabled
from banking.version import get_revision

# The release that ships with a regression. Used only for deployment tests.
DEFECTIVE_REVISION = "1.1.0"


def release_expects_tenant_claim() -> bool:
    """
    True only in the defective release, and only in the test environment.

    The defective release then reads a token claim that tokens issued before
    it do not have, so every authenticated request fails.
    """
    return hooks_enabled() and get_revision() == DEFECTIVE_REVISION