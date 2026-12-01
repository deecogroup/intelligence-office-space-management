"""Fixed bilingual templates for the emails that go out without staff review (US-04 #45).

No AI wording: these are sent automatically, so every word is ours and every value comes
from data. Used by US-08 (#49, "no space, you are #N") and US-09 (#50, "space held for you")
through `channels.service`. The language is the customer's (`replies.reply_language`):
any language other than Vietnamese gets English.

CONFIRM(BeBee workshops): the wording, the sign-off and whether to add the building name.
"""

from dataclasses import dataclass
from datetime import date

from deeco.modules.channels.replies import VEHICLE_NAMES, ReplyLanguage, format_date, reply_subject

SIGN_OFF = {
    "en": "Kind regards,\nBeBee Parking",
    "vi": "Trân trọng,\nBan quản lý bãi xe BeBee",
}
GREETING = {"en": "Dear customer,", "vi": "Kính gửi Quý khách,"}
# DC-41: added by code under every AI reply sent without staff review (`auto_reply.py`).
AI_NOTICE = {
    "en": (
        "This email was written and sent automatically by BeBee's AI assistant. BeBee staff "
        "will confirm any change."
    ),
    "vi": (
        "Thư này do trợ lý AI của BeBee soạn và gửi tự động. Nhân viên BeBee sẽ xác nhận mọi "
        "thay đổi."
    ),
}


def with_ai_notice(body: str, language: str) -> str:
    """The AI reply with the fixed notice under it, in the reply's language (English for
    anything but Vietnamese)."""
    notice = AI_NOTICE["vi" if language == "vi" else "en"]
    return f"{body.rstrip()}\n\n---\n{notice}"


@dataclass(frozen=True)
class RenderedEmail:
    language: ReplyLanguage
    subject: str
    body: str


def _vehicle(vehicle_type: str, language: ReplyLanguage) -> str:
    if vehicle_type not in VEHICLE_NAMES:
        raise ValueError(f"Unknown vehicle type: {vehicle_type}")
    return VEHICLE_NAMES[vehicle_type][language]


def _language(language: str) -> ReplyLanguage:
    return "vi" if language == "vi" else "en"


def waitlist_position(language: str, *, position: int, vehicle_type: str) -> RenderedEmail:
    """US-08: no free space; the customer's place in the queue. Says only the position,
    never a date."""
    if position < 1:
        raise ValueError("A queue position starts at 1.")
    lang = _language(language)
    vehicle = _vehicle(vehicle_type, lang)
    if lang == "vi":
        subject = f"Danh sách chờ chỗ đậu xe: Quý khách ở vị trí số {position}"
        text = (
            f"Cảm ơn Quý khách đã gửi yêu cầu. Hiện tại bãi xe không còn chỗ trống cho "
            f"{vehicle}, nên chúng tôi đã đưa Quý khách vào danh sách chờ. Quý khách đang ở "
            f"vị trí số {position} trong danh sách chờ chỗ {vehicle}.\n\n"
            "Chúng tôi sẽ gửi email cho Quý khách ngay khi có chỗ trống."
        )
    else:
        subject = f"Parking waitlist: you are number {position}"
        text = (
            f"Thank you for your request. There is no free {vehicle} space at the moment, so "
            f"we have added you to the waitlist. You are number {position} in the queue for "
            f"{vehicle} spaces.\n\n"
            "We will email you as soon as a space is free."
        )
    return RenderedEmail(lang, subject, _wrap(lang, text))


def space_held(language: str, *, vehicle_type: str, hold_until: date) -> RenderedEmail:
    """US-09: a space is free and held for the first in the queue. The space type and the
    deadline only: no space number, price or promise of allocation."""
    lang = _language(language)
    vehicle = _vehicle(vehicle_type, lang)
    deadline = format_date(hold_until)
    if lang == "vi":
        subject = "Chúng tôi đang giữ một chỗ đậu xe cho Quý khách"
        text = (
            f"Hiện đã có một chỗ {vehicle} trống và chúng tôi đang giữ chỗ này cho Quý khách "
            f"đến hết ngày {deadline}.\n\n"
            "Vui lòng trả lời email này trước ngày đó để xác nhận Quý khách vẫn cần chỗ. Nếu "
            "chúng tôi không nhận được phản hồi, chỗ này sẽ được dành cho người tiếp theo "
            "trong danh sách chờ."
        )
    else:
        subject = "A parking space is held for you"
        text = (
            f"A {vehicle} space is now free and we are holding it for you until {deadline}.\n\n"
            "Please reply to this email by then to confirm that you still want it. If we do "
            "not hear from you, the space will be offered to the next person on the waitlist."
        )
    return RenderedEmail(lang, subject, _wrap(lang, text))


FIRST_MONTH = {
    "full": {
        "en": "billed as a full month (the space starts before the 15th)",
        "vi": "tính trọn tháng (bắt đầu trước ngày 15)",
    },
    "half": {
        "en": "billed as half a month (the space starts on or after the 15th)",
        "vi": "tính nửa tháng (bắt đầu từ ngày 15 trở đi)",
    },
}


def allocation_confirmation(
    language: str,
    *,
    subject: str | None,
    request_number: int,
    vehicle_type: str,
    plate: str,
    space: str,
    zone: str,
    start_date: date,
    first_month: str,
    card_code: str,
) -> RenderedEmail:
    """US-07: the confirmation staff send when they approve an allocation. Every value comes
    from the approval: space, start date, card code and the first month's fee basis. Staff
    may edit it before sending. No amount: the payment notice (US-20) carries the fee."""
    lang = _language(language)
    vehicle = _vehicle(vehicle_type, lang)
    start = format_date(start_date)
    basis = FIRST_MONTH[first_month][lang]
    if lang == "vi":
        text = (
            f"Cảm ơn Quý khách đã gửi yêu cầu số {request_number}. Chúng tôi xác nhận chỗ đậu "
            f"{vehicle} cho xe {plate}:\n\n"
            f"- Chỗ đậu: {space} (khu {zone})\n"
            f"- Ngày bắt đầu: {start}\n"
            f"- Mã thẻ xe: {card_code}\n"
            f"- Tháng đầu: {basis}\n\n"
            "Chỗ đậu được gia hạn hằng tháng cho đến khi Quý khách báo ngưng. Quý khách nhận "
            "thẻ tại quầy lễ tân từ ngày bắt đầu. Thông báo phí sẽ được gửi riêng.\n\n"
            "Nếu có thông tin nào chưa đúng, vui lòng trả lời email này."
        )
    else:
        text = (
            f"Thank you for request {request_number}. We confirm a {vehicle} space for "
            f"vehicle {plate}:\n\n"
            f"- Space: {space} (zone {zone})\n"
            f"- Start date: {start}\n"
            f"- Parking card: {card_code}\n"
            f"- First month: {basis}\n\n"
            "The space runs month by month until you ask to cancel it. Please collect the card "
            "at the front desk from the start date. The payment notice is sent separately.\n\n"
            "If anything is wrong, please reply to this email."
        )
    return RenderedEmail(lang, reply_subject(subject, lang), _wrap(lang, text))


@dataclass(frozen=True)
class ConfirmedSpace:
    """One vehicle of a confirmation for several (DC-41)."""

    vehicle_type: str
    plate: str
    space: str
    zone: str
    card_code: str


def allocations_confirmation(
    language: str,
    *,
    subject: str | None,
    request_number: int,
    spaces: list[ConfirmedSpace],
    start_date: date,
    first_month: str,
) -> RenderedEmail:
    """DC-41: one confirmation for every vehicle approved together, so the customer gets a
    single email. Every value comes from the approval. One vehicle: `allocation_confirmation`."""
    if len(spaces) == 1:
        one = spaces[0]
        return allocation_confirmation(
            language,
            subject=subject,
            request_number=request_number,
            vehicle_type=one.vehicle_type,
            plate=one.plate,
            space=one.space,
            zone=one.zone,
            start_date=start_date,
            first_month=first_month,
            card_code=one.card_code,
        )
    lang = _language(language)
    start = format_date(start_date)
    basis = FIRST_MONTH[first_month][lang]
    if lang == "vi":
        lines = "\n".join(
            f"{i}. Xe {s.plate} ({_vehicle(s.vehicle_type, lang)}): chỗ đậu {s.space} "
            f"(khu {s.zone}), mã thẻ xe {s.card_code}"
            for i, s in enumerate(spaces, start=1)
        )
        text = (
            f"Cảm ơn Quý khách đã gửi yêu cầu số {request_number}. Chúng tôi xác nhận "
            f"{len(spaces)} chỗ đậu xe:\n\n{lines}\n\n"
            f"- Ngày bắt đầu: {start}\n"
            f"- Tháng đầu: {basis}\n\n"
            "Các chỗ đậu được gia hạn hằng tháng cho đến khi Quý khách báo ngưng. Quý khách "
            "nhận thẻ tại quầy lễ tân từ ngày bắt đầu. Thông báo phí sẽ được gửi riêng.\n\n"
            "Nếu có thông tin nào chưa đúng, vui lòng trả lời email này."
        )
    else:
        lines = "\n".join(
            f"{i}. Vehicle {s.plate} ({_vehicle(s.vehicle_type, lang)}): space {s.space} "
            f"(zone {s.zone}), parking card {s.card_code}"
            for i, s in enumerate(spaces, start=1)
        )
        text = (
            f"Thank you for request {request_number}. We confirm {len(spaces)} parking "
            f"spaces:\n\n{lines}\n\n"
            f"- Start date: {start}\n"
            f"- First month: {basis}\n\n"
            "The spaces run month by month until you ask to cancel them. Please collect the "
            "cards at the front desk from the start date. The payment notice is sent "
            "separately.\n\n"
            "If anything is wrong, please reply to this email."
        )
    return RenderedEmail(lang, reply_subject(subject, lang), _wrap(lang, text))


def _wrap(language: ReplyLanguage, text: str) -> str:
    return f"{GREETING[language]}\n\n{text}\n\n{SIGN_OFF[language]}"


def hold_reminder(language: str, *, spaces: str, until: str) -> RenderedEmail:
    """US-24 (#70): the friendly reminder 4 working hours before the spaces held for a
    request are released. `spaces` ("1 car space") and `until` (time and date) are written
    by code in the same language."""
    lang = _language(language)
    if lang == "vi":
        subject = "Nhắc nhẹ: BeBee đang giữ chỗ đậu xe cho Quý khách"
        text = (
            f"BeBee xin nhắc Quý khách: chúng tôi vẫn đang giữ {spaces} cho Quý khách đến "
            f"{until}.\n\n"
            "Nếu Quý khách vẫn muốn đăng ký, xin vui lòng trả lời email này để xác nhận trước "
            "thời điểm đó. Sau thời điểm này, chỗ đậu sẽ được trả lại cho khách hàng khác.\n\n"
            "Nếu Quý khách đã xác nhận, xin vui lòng bỏ qua email này. Cảm ơn Quý khách!"
        )
    else:
        subject = "A friendly reminder: your parking spaces are on hold"
        text = (
            f"Just a friendly reminder: we are still holding {spaces} for you until "
            f"{until}.\n\n"
            "If you would like to go ahead, please reply to this email to confirm before then. "
            "After that time the spaces will be released for other customers.\n\n"
            "If you have already confirmed, please ignore this email. Thank you!"
        )
    return RenderedEmail(lang, subject, _wrap(lang, text))


def hold_released(language: str, *, spaces: str) -> RenderedEmail:
    """US-24 (#70): the spaces held for a request were released at the end of the hold,
    unconfirmed. A reply reopens the request."""
    lang = _language(language)
    if lang == "vi":
        subject = "BeBee đã trả lại chỗ đậu xe đang giữ cho Quý khách"
        text = (
            f"Do chưa nhận được xác nhận của Quý khách trong thời gian giữ chỗ, BeBee đã trả "
            f"lại {spaces} đã giữ cho Quý khách.\n\n"
            "Nếu Quý khách vẫn cần chỗ đậu xe, xin vui lòng trả lời email này; chúng tôi sẽ "
            "kiểm tra lại chỗ trống cho Quý khách."
        )
    else:
        subject = "Your parking spaces on hold have been released"
        text = (
            f"As we did not receive your confirmation in time, we have released the {spaces} "
            "we were holding for you.\n\n"
            "If you still need parking, please reply to this email and we will check the free "
            "spaces for you again."
        )
    return RenderedEmail(lang, subject, _wrap(lang, text))
