"""Fixed bilingual templates for the emails that go out without staff review (US-04 #45).

No AI wording: these are sent automatically, so every word is ours and every value comes
from data. Used by US-08 (#49, "no space, you are #N") and US-09 (#50, "space held for you")
through `channels.service`. The language is the customer's (`replies.reply_language`):
any language other than Vietnamese gets English.

CONFIRM(BeBee workshops): the wording, the sign-off and whether to add the building name.
"""

from dataclasses import dataclass
from datetime import date

from deeco.modules.channels.replies import VEHICLE_NAMES, ReplyLanguage, format_date

SIGN_OFF = {
    "en": "Kind regards,\nBeBee Parking",
    "vi": "Trân trọng,\nBan quản lý bãi xe BeBee",
}
GREETING = {"en": "Dear customer,", "vi": "Kính gửi Quý khách,"}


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


def _wrap(language: ReplyLanguage, text: str) -> str:
    return f"{GREETING[language]}\n\n{text}\n\n{SIGN_OFF[language]}"
