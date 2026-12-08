"""The vehicle owner the email names, found in Directory by name (DC-82).

A customer often names the owner ("xe của chị Võ Thị Em") without their email. When the
requesting company has exactly one active member with that full name, code fills in the
member's email: the draft then does not ask for it, and approval finds the owner as if the
email had given it. No match, or two members with the name, leaves the email missing, so
the draft asks for it as before. The AI is not involved: this is a Directory lookup.

The same goes for the brand and model (DC-84): a plate the email gives that is already an
active vehicle of the requesting company ("switch to my other scooter 59X1-777.01") takes
its brand and model from Directory, so the draft does not ask for what BeBee already has.
"""

import uuid

from sqlalchemy.orm import Session

from deeco.modules.channels import analysis
from deeco.modules.channels.analysis import Extracted, PlateValue, VehicleDetails
from deeco.modules.directory import service as directory


def fill_from_directory(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID | None,
    extracted: Extracted,
    request_type: str | None,
) -> Extracted:
    """The details with the email of each named owner who is a member of the company, the
    brand and model of each plate that is already one of the company's vehicles, and the
    missing fields worked out again. Unchanged when nothing is found."""
    if company_id is None or request_type not in analysis.REQUIRED_FIELDS:
        return extracted

    def email_of(name: str | None, email: str | None) -> str | None:
        if email or not name:
            return None
        member = directory.find_member_by_name(session, tenant_id, company_id, name)
        return member.email if member is not None else None

    def model_of(plate: PlateValue | None, model: str | None) -> str | None:
        if model or plate is None:
            return None
        vehicle = directory.find_vehicle_by_plate(session, tenant_id, plate.text)
        if vehicle is None or vehicle.company.id != company_id:
            return None
        return vehicle.brand_model

    def filled(vehicle: VehicleDetails, email: str | None, model: str | None) -> VehicleDetails:
        changes = {k: v for k, v in (("owner_email", email), ("vehicle_model", model)) if v}
        return vehicle.model_copy(update=changes) if changes else vehicle

    update: dict[str, object] = {}
    found = email_of(extracted.vehicle_owner, extracted.owner_email)
    if found:
        update["owner_email"] = found
    model = model_of(extracted.plate, extracted.vehicle_model)
    if model:
        update["vehicle_model"] = model
    vehicles: list[VehicleDetails] = [
        filled(
            v,
            email_of(v.vehicle_owner, v.owner_email),
            model_of(v.plate, v.vehicle_model),
        )
        for v in extracted.vehicles
    ]
    if vehicles != extracted.vehicles:
        update["vehicles"] = vehicles
    if not update:
        return extracted
    return analysis.for_type(extracted.model_copy(update=update), request_type)
