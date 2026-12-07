"""The vehicle owner the email names, found in Directory by name (DC-82).

A customer often names the owner ("xe của chị Võ Thị Em") without their email. When the
requesting company has exactly one active member with that full name, code fills in the
member's email: the draft then does not ask for it, and approval finds the owner as if the
email had given it. No match, or two members with the name, leaves the email missing, so
the draft asks for it as before. The AI is not involved: this is a Directory lookup.
"""

import uuid

from sqlalchemy.orm import Session

from deeco.modules.channels import analysis
from deeco.modules.channels.analysis import Extracted, VehicleDetails
from deeco.modules.directory import service as directory


def fill_from_directory(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID | None,
    extracted: Extracted,
    request_type: str | None,
) -> Extracted:
    """The details with the email of each named owner who is a member of the company, and
    the missing fields worked out again. Unchanged when nothing is found."""
    if company_id is None or request_type not in analysis.REQUIRED_FIELDS:
        return extracted

    def email_of(name: str | None, email: str | None) -> str | None:
        if email or not name:
            return None
        member = directory.find_member_by_name(session, tenant_id, company_id, name)
        return member.email if member is not None else None

    update: dict[str, object] = {}
    found = email_of(extracted.vehicle_owner, extracted.owner_email)
    if found:
        update["owner_email"] = found
    vehicles: list[VehicleDetails] = []
    for vehicle in extracted.vehicles:
        found_for = email_of(vehicle.vehicle_owner, vehicle.owner_email)
        vehicles.append(
            vehicle.model_copy(update={"owner_email": found_for}) if found_for else vehicle
        )
    if vehicles != extracted.vehicles:
        update["vehicles"] = vehicles
    if not update:
        return extracted
    return analysis.for_type(extracted.model_copy(update=update), request_type)
