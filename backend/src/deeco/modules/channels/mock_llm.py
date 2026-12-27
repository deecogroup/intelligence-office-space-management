"""Stand-ins for the Anthropic client with the same `create` shape (#41).

`MockTransport` is what `MOCK_LLM=1` uses: simple keyword and pattern rules, so local work
and demos run without a key and give plausible labels. It is not a model and is not scored
in the AI test set. `FixedTransport` returns given answers or errors in order, for tests.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

MOCK_MODEL = "mock"


@dataclass
class MockUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class MockBlock:
    type: str
    name: str | None = None
    input: Any = None
    text: str | None = None


@dataclass
class MockResponse:
    content: list[MockBlock]
    stop_reason: str = "tool_use"
    model: str = MOCK_MODEL
    usage: MockUsage = field(default_factory=MockUsage)


def tool_response(tool_name: str, data: Any, **kwargs: Any) -> MockResponse:
    return MockResponse(content=[MockBlock(type="tool_use", name=tool_name, input=data)], **kwargs)


class FixedTransport:
    """Returns each item in turn: a dict (the tool input), a response object, or an
    exception to raise. Records the params of every call in `calls`."""

    def __init__(self, *items: Any, tool_name: str = "record_request") -> None:
        self.items = list(items)
        self.tool_name = tool_name
        self.calls: list[dict] = []

    def create(self, **params: Any) -> Any:
        self.calls.append(params)
        if not self.items:
            raise AssertionError("FixedTransport has no answer left for this call")
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, dict):
            # The tool of this call, so one transport serves analyse and draft calls.
            name = called_tool(params) or self.tool_name
            return tool_response(name, item, usage=MockUsage(100, 50))
        return item


# Rule-based mock for MOCK_LLM=1

_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("card_replacement", ("mat the", "the hong", "cap lai the", "lost card", "card", "chip")),
    ("fee_dispute", ("phi", "hoa don", "thong bao", "invoice", "fee", "charge", "notice")),
    ("cancel_space", ("huy", "ngung gui", "tra cho", "cancel", "terminate", "stop parking")),
    ("change_vehicle", ("doi xe", "thay xe", "doi bien", "change vehicle", "new car", "replace")),
    ("adjust_space", ("dieu chinh", "chuyen cho", "gia han", "adjust", "extend", "move")),
    ("new_space", ("dang ky", "them cho", "register", "new space", "parking space", "sign up")),
]
_PLATE = re.compile(
    r"(?<![0-9A-Za-z])\d{2}\s*-?\s*[A-ZĐ][A-Z0-9Đ]?\s*[-.]?\s*(?:\d{3}[.\s]?\d{2}|\d{4,5})(?!\d)",
    re.IGNORECASE,
)
_DATE = re.compile(r"(?<!\d)\d{1,2}[/.\-]\d{1,2}(?:[/.\-]\d{2,4})?(?!\d)")
_NOTICE = re.compile(r"\b(?:TB|INV|HD)[-\s]?\d{3,}[-\d]*\b", re.IGNORECASE)
# US-06: "Chủ xe: Nguyễn Văn A", "owner: Jane Doe", up to the end of the line or a comma.
_OWNER = re.compile(
    r"(?:t[eê]n\s+)?(?:ch[uủ]\s+xe|owner|đứng\s+tên|dung\s+ten)\s*(?:is|l[aà])?\s*[:\-]?\s*"
    r"(?P<name>[^\n,.;:()]{2,60})",
    re.IGNORECASE,
)
# "Email chủ xe: a@b.vn", "owner email: a@b.com": an address after the word email.
_OWNER_EMAIL = re.compile(
    r"e-?mail[^@\n]{0,30}?[:\-]?\s*<?(?P<email>[^\s@<>,;:()]+@[^\s@<>,;:()]+\.[A-Za-z]{2,})",
    re.IGNORECASE,
)
# The sender says the vehicle is their own ("for me", "my car", "xe của tôi"). "Cho tôi"
# alone is not enough: "cho tôi hỏi" is "may I ask".
_FOR_SENDER = (
    "for me",
    "for myself",
    "my car",
    "my motorbike",
    "my scooter",
    "my bicycle",
    "my bike",
    "my own",
    "dang ky cho toi",
    "dang ky cho em",
    "xe cua toi",
    "xe cua em",
    "toi dung ten",
)
# US-31: a reply that takes the request back. Only on a reply (a thread), as the prompt.
_WITHDRAW_WORDS = (
    "khong can nua",
    "khong dang ky nua",
    "khong lay cho nua",
    "huy yeu cau",
    "no longer need",
    "not interested",
    "changed our mind",
    "changed my mind",
    "cancel my request",
    "cancel the request",
)
_BRANDS = (
    "Toyota|Honda|Yamaha|Kia|Hyundai|Mazda|Ford|VinFast|Mercedes|BMW|Suzuki|Piaggio|Vespa"
    "|Mitsubishi|Nissan|Lexus|Chevrolet|Peugeot|SYM"
)
# A brand and up to two model words ("Toyota Vios", "Honda SH 150i"), never a plate.
_MODEL = re.compile(
    rf"\b(?:{_BRANDS})\b(?:\s+(?!\d{{2}}\s*-?\s*[A-Z])(?:[A-Z][A-Za-z0-9]*|\d{{2,3}}[a-z]{{0,2}})\b){{0,2}}"
)


def _ascii(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    return "".join(
        c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
    ).casefold()


def called_tool(params: dict) -> str | None:
    """The tool a call answers through: the forced one, else the only one it offers."""
    forced = params.get("tool_choice", {}).get("name")
    if forced:
        return forced
    tools = params.get("tools") or []
    return tools[0].get("name") if len(tools) == 1 else None


class MockTransport:
    def create(self, **params: Any) -> MockResponse:
        tool = called_tool(params)
        if tool == "write_reply":
            return _mock_draft(params["messages"][-1]["content"])
        if tool == "pick_guide":
            return _mock_help(params["messages"][-1]["content"])
        if tool == "record_hold_answer":
            return _mock_hold_answer(params["messages"][-1]["content"])
        if tool == "record_remaining_answer":
            return _mock_remaining_answer(params["messages"][-1]["content"])
        if tool == "record_attachment":
            # US-32: the mock cannot see an image or a PDF; it finds no vehicle.
            return tool_response(tool, {"rows": []})
        text = params["messages"][-1]["content"]
        email = text.split("<email>", 1)[-1]
        plain = _ascii(email)
        kind = next((t for t, words in _RULES if any(w in plain for w in words)), "other")
        vietnamese = any(c in email for c in "ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệ") or any(
            w in plain for w in (" xe ", "cho ", "dang ky", "cam on")
        )
        dates = _DATE.findall(email)
        plate = _PLATE.search(email)
        notice = _NOTICE.search(email)
        owner = _OWNER.search(email)
        owner_email = _OWNER_EMAIL.search(email)
        model = _MODEL.search(email)
        vehicle = (
            "scooter"
            if any(w in plain for w in ("xe may", "scooter", "motorbike", "xe tay ga"))
            else "bicycle"
            if re.search(r"\b(?:xe dap|bicycles?|bikes?|e-bikes?)\b", plain)
            else "car"
            if any(w in plain for w in ("o to", "xe hoi", " car"))
            else None
        )
        data = {
            "type": kind,
            "summary": "Yêu cầu của khách (mock)." if vietnamese else "Customer request (mock).",
            "summary_en": f"Mock label: {kind}.",
            "language": "vi" if vietnamese else "en",
            "vehicle_type": vehicle,
            "vehicle_owner_text": owner.group("name").strip() if owner else None,
            "owner_email_text": owner_email.group("email") if owner_email else None,
            "owner_is_sender": any(w in plain for w in _FOR_SENDER),
            "vehicle_model_text": model.group(0) if model else None,
            "plate_text": plate.group(0) if plate else None,
            # A cancellation's date is when the space stops (prompt rule).
            "start_date_text": None if kind == "cancel_space" else (dates[0] if dates else None),
            "end_date_text": (
                (dates[0] if dates else None)
                if kind == "cancel_space"
                else (dates[1] if len(dates) > 1 else None)
            ),
            "relative_start_date": None,
            "relative_end_date": None,
            "notice_number": notice.group(0) if notice else None,
            "missing_fields": [],
            "unclear": False,
            "withdrawn": "<thread>" in text and any(w in plain for w in _WITHDRAW_WORDS),
        }
        return tool_response("record_request", data, usage=MockUsage(len(text) // 4, 120))


_PLACEHOLDER_NAME = re.compile(r"^\{\{([a-z_]+)\}\}:", re.MULTILINE)


def _mock_draft(text: str) -> MockResponse:
    """A fixed acknowledgement in the asked language, with the placeholders it was offered;
    it asks for the missing details when the task says so (US-06), or for the vehicle type
    (US-05)."""
    names = set(_PLACEHOLDER_NAME.findall(text))
    vietnamese = "<language>vi</language>" in text
    ref = " ({{request_number}})" if "request_number" in names else ""
    plate = "plate" in names
    ask_vehicle = "a scooter or a bicycle" in text
    ask_details = "missing_details" in names
    follow_up = "still needs" in text
    # US-05: code's free-space paragraph comes first, before anything the reply asks for.
    free = "\n\n{{free_spaces}}\n\n" if "free_spaces" in names else " "
    # US-24: code's hold paragraph (spaces, price, deadline) when the spaces are held.
    held = "hold_details" in names
    if held:
        free = "\n\n{{hold_details}}"
    confirmed = "for confirming" in text
    if vietnamese:
        about = " cho xe biển số {{plate}}" if plate else ""
        if ask_details:
            then = (
                "Để tiếp tục, xin Quý khách vui lòng phản hồi email này với thông tin còn thiếu:"
                "\n{{missing_details}}"
            )
            if follow_up:
                about, ref = "", ""
        elif ask_vehicle:
            then = "Xin Quý khách cho biết chỗ đậu dành cho ô tô, xe máy hay xe đạp."
        elif held:
            then = ""
        elif confirmed:
            then = "Bộ phận quản lý bãi xe sẽ hoàn tất đăng ký và gửi xác nhận cho Quý khách."
        else:
            then = "Bộ phận quản lý bãi xe sẽ kiểm tra và phản hồi sớm."
        body = (
            "Kính gửi Quý khách,\n\n"
            f"Chúng tôi đã nhận được yêu cầu{ref} của Quý khách{about}.{free}{then}"
            "\n\nTrân trọng,\nBan quản lý bãi xe BeBee"
        )
    else:
        about = " for plate {{plate}}" if plate else ""
        if ask_details:
            then = (
                "To go on, please reply to this email with the details still missing:"
                "\n{{missing_details}}"
            )
            if follow_up:
                about, ref = "", ""
        elif ask_vehicle:
            then = "Could you tell us whether the space is for a car, a scooter or a bicycle?"
        elif held:
            then = ""
        elif confirmed:
            then = "BeBee staff will finish the registration and send you the confirmation."
        else:
            then = "BeBee staff will check it and reply soon."
        body = (
            "Dear Customer,\n\n"
            f"Thank you, we have received your request{ref}{about}.{free}{then}"
            "\n\nKind regards,\nBeBee Parking"
        )
    return tool_response("write_reply", {"body": body}, usage=MockUsage(len(text) // 4, 80))


_CONFIRM_WORDS = ("xac nhan", "dong y", "confirm", "yes", "go ahead")
_DECLINE_WORDS = ("khong can", "huy", "no thanks", "cancel", "not needed")


def _mock_help(text: str) -> MockResponse:
    """DC-85: the guide that is open, so local demos need no key."""
    guide = re.search(r"<guide_open>([^<]*)</guide_open>", text)
    guide_id = guide.group(1) if guide and guide.group(1) != "none" else None
    return tool_response("pick_guide", {"guide_id": guide_id}, usage=MockUsage(len(text) // 4, 10))


def _mock_remaining_answer(text: str) -> MockResponse:
    """DC-100: accept or decline by the same keywords as the hold answer."""
    answer = _mock_hold_answer(text).content[0].input["answer"]
    return tool_response(
        "record_remaining_answer",
        {"answer": "accept" if answer == "confirm" else answer},
        usage=MockUsage(len(text) // 4, 10),
    )


def _mock_hold_answer(text: str) -> MockResponse:
    """US-24: confirm or decline by keywords in the reply, otherwise unclear."""
    plain = _ascii(text.split("<email>", 1)[-1])
    if any(w in plain for w in _DECLINE_WORDS):
        answer = "decline"
    elif any(w in plain for w in _CONFIRM_WORDS):
        answer = "confirm"
    else:
        answer = "unclear"
    return tool_response(
        "record_hold_answer", {"answer": answer}, usage=MockUsage(len(text) // 4, 10)
    )
