"""Office spaces rules worked out in code (DC-75 to DC-77): pure functions, tested on their own.

Money is whole VND, rounded half up; seats are rounded down (part of a seat is no seat).
"""

from decimal import ROUND_HALF_UP, Decimal


def seats_for_area(area_m2: Decimal | None, m2_per_seat: Decimal) -> int | None:
    """Seats a room of this area suggests: area ÷ m² per seat, rounded down (part of a seat is
    no seat). None without an area or when not even one seat fits."""
    if area_m2 is None or area_m2 <= 0:
        return None
    seats = int(area_m2 // m2_per_seat)
    return seats if seats >= 1 else None


def monthly_service_fee(service_fee_per_m2: int | None, area_m2: Decimal) -> int | None:
    """A private office's service charge per month: rate per m² × area, whole VND, half up."""
    if service_fee_per_m2 is None:
        return None
    return int((Decimal(service_fee_per_m2) * area_m2).quantize(Decimal(1), ROUND_HALF_UP))


def lease_fees(
    kind: str,
    monthly_fee: int,
    service_fee_per_m2: int | None,
    area_m2: Decimal,
    seats: int | None,
) -> tuple[int, int | None, int | None]:
    """A lease's monthly fee, seat fee and service charge from its room.

    Private office: the room's fee, no seat fee, and the service charge per m² × area.
    Cowork: the seat fee × seats, the seat fee kept, no service charge (the seat fee
    includes it).
    """
    if kind == "cowork":
        return monthly_fee * (seats or 0), monthly_fee, None
    return monthly_fee, None, monthly_service_fee(service_fee_per_m2, area_m2)


def proposed_deposit(deposit_months: int, monthly_fee: int, service_fee: int | None) -> int:
    """The deposit a new lease proposes: deposit months × (fee + service charge) a month."""
    return deposit_months * (monthly_fee + (service_fee or 0))


def prorate(monthly_fee: int, days: int, days_in_month: int) -> int:
    """A month's fee for the days leased in it (DC-78): fee × days ÷ days in the month, whole
    VND rounded half up. A full month is exactly the fee."""
    if days >= days_in_month:
        return monthly_fee
    return int((Decimal(monthly_fee) * days / days_in_month).quantize(Decimal(1), ROUND_HALF_UP))
