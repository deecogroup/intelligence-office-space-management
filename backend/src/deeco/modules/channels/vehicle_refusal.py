"""#95: the reply that tells a customer why a vehicle change cannot be done; #97: the reply
that asks for the new plate when the plate given is the one on the space already.

Written by code from the refusal's reason, never by the AI, in Vietnamese and English. It
names only the customer's own plate and space: never the member or company another plate
belongs to (PDPL). Staff check it, may edit it, and send it with the usual staff reply.
It opens with the generic greeting; `vehicle_change` makes it the sender's (`greeting`).
"""

from deeco.modules.channels.schemas import RefusalReason
from deeco.modules.parking.schemas import ConfirmationDraft

_TYPES = {"vi": {"car": "ô tô", "scooter": "xe máy"}, "en": {"car": "car", "scooter": "scooter"}}


def refusal_drafts(
    reason: RefusalReason,
    *,
    language: str | None,
    plate: str,
    space: str | None = None,
    space_type: str | None = None,
    vehicle_type: str | None = None,
) -> list[ConfirmationDraft]:
    """Both languages, the customer's first (Vietnamese when unknown)."""
    first = "en" if language == "en" else "vi"
    second = "vi" if first == "en" else "en"
    facts = (reason, plate, space, space_type, vehicle_type)
    return [_vi(*facts) if lang == "vi" else _en(*facts) for lang in (first, second)]


def _vi(reason, plate, space, space_type, vehicle_type) -> ConfirmationDraft:
    at = f" ở chỗ {space}" if space else ""
    if reason == "not_in_company":
        text = (
            f"BeBee chưa thể đổi xe{at} sang xe biển {plate}, vì xe này không được đăng ký cho "
            "công ty của anh/chị. Vui lòng kiểm tra lại biển số và trả lời email này với biển "
            "số đúng."
        )
    elif reason == "not_allowed":
        text = (
            f"BeBee chưa thể đổi xe{at} sang xe biển {plate}, vì thành viên chỉ được yêu cầu "
            "đổi xe của chính mình. Vui lòng nhờ quản trị viên của công ty gửi yêu cầu này "
            "cho BeBee."
        )
    elif reason == "not_holders_vehicle":
        text = (
            f"BeBee chưa thể đổi xe{at} sang xe biển {plate}, vì xe này không phải của người "
            "đang giữ chỗ. Đổi sang xe của người khác là chuyển nhượng chỗ đậu, hiện BeBee "
            "chưa hỗ trợ. Nếu muốn đổi sang một xe khác của người giữ chỗ, vui lòng trả lời "
            f"email này với biển số xe đó. Nếu xe {plate} cần một chỗ đậu riêng, vui lòng gửi "
            "yêu cầu đăng ký chỗ đậu mới."
        )
    else:
        types = _TYPES["vi"]
        text = (
            f"BeBee chưa thể đổi xe{at} sang xe biển {plate}, vì chỗ {space} dành cho "
            f"{types.get(space_type, space_type)}, còn xe {plate} là "
            f"{types.get(vehicle_type, vehicle_type)}. Đổi loại xe cần một chỗ đậu khác "
            "loại: vui lòng gửi yêu cầu điều chỉnh chỗ đậu."
        )
    body = f"Kính gửi Quý khách,\n\n{text}\n\nTrân trọng,\nBan quản lý BeBee"
    subject = "Về yêu cầu đổi xe" + (f" cho chỗ {space}" if space else "")
    return ConfirmationDraft(language="vi", subject=subject, body=body)


def _en(reason, plate, space, space_type, vehicle_type) -> ConfirmationDraft:
    on = f" on parking space {space}" if space else ""
    if reason == "not_in_company":
        text = (
            f"We cannot change the vehicle{on} to {plate}, because this vehicle is not "
            "registered to your company. Please check the plate number and reply to this "
            "email with the correct one."
        )
    elif reason == "not_allowed":
        text = (
            f"We cannot change the vehicle{on} to {plate}, because members may ask only for "
            "changes to their own vehicles. Please ask your company administrator to send "
            "us this request."
        )
    elif reason == "not_holders_vehicle":
        text = (
            f"We cannot change the vehicle{on} to {plate}, because this vehicle does not "
            "belong to the person who holds the space. Moving a space to another person's "
            "vehicle is a transfer, which BeBee does not support yet. To change to another of "
            "the holder's vehicles, please reply to this email with its plate number. If "
            f"{plate} needs a space of its own, please send us a request for a new parking space."
        )
    else:
        types = _TYPES["en"]
        text = (
            f"We cannot change the vehicle{on} to {plate}, because space {space} is for a "
            f"{types.get(space_type, space_type)} and {plate} is a "
            f"{types.get(vehicle_type, vehicle_type)}. A different vehicle type needs a "
            "different space: please send us a request to adjust your parking space."
        )
    body = f"Dear Customer,\n\n{text}\n\nBest regards,\nBeBee Building Management"
    subject = "About your vehicle change request" + (f" for space {space}" if space else "")
    return ConfirmationDraft(language="en", subject=subject, body=body)


def same_vehicle_drafts(*, language: str | None, plate: str, space: str) -> list[ConfirmationDraft]:
    """#97: the "new" plate is already the vehicle on the space. The reply says so and asks
    for the new vehicle's plate, brand and model; nothing else. Customer's language first."""
    vi = ConfirmationDraft(
        language="vi",
        subject=f"Về yêu cầu đổi xe cho chỗ {space}",
        body=(
            "Kính gửi Quý khách,\n\n"
            f"Xe biển {plate} hiện đã là xe đang sử dụng chỗ {space}, nên BeBee chưa có thay "
            "đổi nào cần thực hiện. Nếu anh/chị muốn đổi sang một xe khác, vui lòng trả lời "
            "email này với biển số, hãng và dòng xe của xe mới.\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        ),
    )
    en = ConfirmationDraft(
        language="en",
        subject=f"About your vehicle change request for space {space}",
        body=(
            "Dear Customer,\n\n"
            f"{plate} is already the vehicle using parking space {space}, so there is nothing "
            "for us to change yet. If you would like to change to another vehicle, please "
            "reply to this email with the new vehicle's plate number, brand and model.\n\n"
            "Best regards,\nBeBee Building Management"
        ),
    )
    return [en, vi] if language == "en" else [vi, en]
