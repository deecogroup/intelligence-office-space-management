"""What a member may ask BeBee to do, by role (issue #23, Permissions).

The matrix is plain data, the shape it will have as a tenant setting:
request type -> role -> scope.

- any: yes, for any vehicle of the member's company
- own: only for the member's own vehicles
- none: no
"""

import uuid

from deeco.modules.directory.schemas import RequestType

ANY, OWN, NONE = "any", "own", "none"

Matrix = dict[str, dict[str, str]]

# CONFIRM(#23, BeBee): these are the proposed defaults, not yet agreed.
DEFAULT_MATRIX: Matrix = {
    # Any active member of the company may ask for a space, for any of its vehicles: the
    # sender's address is matched to the member in Directory first (US-02). The lease
    # limit (DC-46) and staff approval still apply.
    RequestType.NEW_SPACE: {"administrator": ANY, "member": ANY},
    RequestType.CHANGE_VEHICLE: {"administrator": ANY, "member": OWN},
    # A space is held through a vehicle and its owner, so "a space the member holds" is OWN.
    RequestType.ADJUST_SPACE: {"administrator": ANY, "member": OWN},
    RequestType.CANCEL_SPACE: {"administrator": ANY, "member": NONE},
    RequestType.FEE_DISPUTE: {"administrator": ANY, "member": NONE},
    RequestType.CARD_REPLACEMENT: {"administrator": ANY, "member": OWN},
    RequestType.OTHER: {"administrator": ANY, "member": NONE},
}

# These are about one existing vehicle, so they cannot be decided without it.
# CONFIRM(#44, Bao): for a vehicle change it is the vehicle now on the space.
NEEDS_VEHICLE = frozenset(
    {
        RequestType.CHANGE_VEHICLE,
        RequestType.ADJUST_SPACE,
        RequestType.CANCEL_SPACE,
        RequestType.CARD_REPLACEMENT,
    }
)


def matrix_for(tenant_id: uuid.UUID) -> Matrix:
    """The tenant's matrix.

    CONFIRM(#20, Di): read it from `tenants.settings` once that table exists. Until
    then every tenant gets the defaults, and changing them needs a release.
    """
    return DEFAULT_MATRIX


def scope_for(matrix: Matrix, role: str, request_type: RequestType) -> str:
    """Anything the matrix does not grant is refused, unknown roles included."""
    scope = matrix.get(request_type, {}).get(role, NONE)
    return scope if scope in (ANY, OWN) else NONE
