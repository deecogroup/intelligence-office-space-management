"""DC-100: a New space request for more spaces than the company's lease still allows.

The first reply says how many spaces the company has left and asks whether the customer wants
to register those first, together with any missing details (`{{free_spaces}}`, written here by
code). The price is told only after the customer agrees, for the spaces that fit; then the
request follows the usual path (`holds.py`). A customer who does not agree gets a reply without
a price, and the request stays with staff.

The AI only reads the customer's answer (`accept`, `decline`, `unclear`); code stores it in
`Extracted.remaining_answer` and decides what follows. The question is asked on its own at most
once (`offered_alone`), after which an unclear answer goes to staff.
"""

import logging
import time
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.modules.channels import llm, replies, service
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import ReplyDraft, Request, RequestMessage
from deeco.modules.channels.replies import ReplyLanguage

logger = logging.getLogger("deeco.channels.remaining")

# (vehicle type, how many asked for, spaces left, type known): `availability.lease_shortfall`.
Short = list[tuple[str, int, int, bool]]

# The end of every offer. A sent reply with this text made the offer (`_offered`), so keep the
# old text recognised when changing it.
OFFER_END: dict[str, str] = {
    "en": "If you agree, please tell us which vehicles to register first.",
    "vi": "Nếu đồng ý, Quý khách vui lòng cho biết những xe cần đăng ký trước.",
}


def fitting(wanted: list[tuple[str, int]], short: Short) -> list[tuple[str, int]]:
    """What of the request the lease has room for, per vehicle type; empty when nothing."""
    left = {vehicle_type: room for vehicle_type, _, room, known in short if known}
    fits = [(t, min(count, left.get(t, count))) for t, count in wanted]
    return [(t, count) for t, count in fits if count > 0]


def note(short: Short, wanted: list[tuple[str, int]], language: ReplyLanguage) -> str:
    """How many spaces the company has left and, when some can be registered, whether the
    customer wants those first. Every word and number written by code."""
    paragraphs = [_left_line(*item, language) for item in short]
    question = _question(short, wanted, language)
    if question:
        paragraphs.append(f"{question} {OFFER_END[language]}")
    return "\n\n".join(paragraphs)


def _question(short: Short, wanted: list[tuple[str, int]], language: ReplyLanguage) -> str | None:
    if not all(known for *_, known in short):
        # Some vehicle has no type yet, so code cannot say how many fit.
        if not any(left for _, _, left, _ in short):
            return None
        return (
            "Nếu số xe vượt quá số chỗ còn lại, Quý khách có muốn đăng ký trước số chỗ còn lại "
            "không?"
            if language == "vi"
            else "If you need more than this, would you like to register the spaces left first?"
        )
    fits = fitting(wanted, short)
    if not fits:
        return None
    spaces = replies.spaces_text(fits, language)
    return (
        f"Quý khách có muốn đăng ký trước **{spaces}** không?"
        if language == "vi"
        else f"Would you like to register **{spaces}** first?"
    )


def _left_line(
    vehicle_type: str, asked: int, left: int, type_known: bool, language: ReplyLanguage
) -> str:
    """How many spaces of the type the company can still register, held ones counted as used.
    Without `type_known`, `asked` counts all the vehicles of the request."""
    name = replies.VEHICLE_NAMES[vehicle_type][language]
    spaces = replies.spaces_text([(vehicle_type, left)], language)
    if language == "vi":
        if left == 0:
            return f"Theo hợp đồng, công ty của Quý khách hiện **không còn chỗ {name}** nào."
        wanted = f"là {asked} chỗ" if type_known else f"có {asked} xe"
        return (
            f"Theo hợp đồng, công ty của Quý khách hiện chỉ còn **{spaces}**, trong khi yêu cầu "
            f"{wanted}."
        )
    if left == 0:
        return f"Under its lease, your company currently has **no {name} spaces left**."
    wanted = f"{asked}" if type_known else f"{asked} vehicles"
    return (
        f"Under its lease, your company currently has only **{spaces} left**, and this request "
        f"is for {wanted}."
    )


# The customer's answer


def offered_alone(session: Session, request: Request) -> bool:
    """A reply that asked only this question was already sent."""
    return (
        session.scalar(
            select(ReplyDraft.id)
            .where(
                ReplyDraft.tenant_id == request.tenant_id,
                ReplyDraft.request_id == request.id,
                ReplyDraft.status == "sent",
                ReplyDraft.instruction == replies.OFFER_REMAINING,
            )
            .limit(1)
        )
        is not None
    )


def read_answer(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    settings: Settings,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Read the latest customer email as the answer to the offer in the last reply sent, and
    store `accept` or `decline`. Returns the answer; None when nothing was offered or the call
    failed (the request then counts as not answered). Commits."""
    request = _request(session, tenant_id, request_id)
    message = _latest_answer(session, request) if request is not None else None
    if message is None:
        session.rollback()
        return None
    try:
        answer = llm.read_remaining_answer(
            session,
            llm.LlmContext(tenant_id=tenant_id, request_id=request_id, message_id=message.id),
            subject=message.subject,
            body=message.body_text or "",
            settings=settings,
            transport=transport,
            sleep=sleep,
        )
    except llm.LlmError as exc:
        # The call row is kept.
        session.commit()
        logger.warning("offer answer not read request=%s reason=%s", request_id, exc.reason)
        return None
    request = _request(session, tenant_id, request_id, lock=True)
    if answer != "unclear" and request is not None and request.extracted:
        extracted = Extracted.model_validate(request.extracted)
        update: dict[str, object] = {"remaining_answer": answer}
        if answer == "accept":
            # Fewer vehicles than first asked for is what the customer agreed to.
            update["count_check"] = None
        request.extracted = extracted.model_copy(update=update).model_dump(mode="json")
        audit.record(
            tenant_id=tenant_id,
            actor=service.SYSTEM_ACTOR,
            action="remaining_spaces_answer",
            entity="request",
            entity_id=request_id,
            changes={"answer": answer, "message_id": message.id},
        )
    session.commit()
    logger.info("offer answer read request=%s answer=%s", request_id, answer)
    return answer


def _latest_answer(session: Session, request: Request) -> RequestMessage | None:
    """The latest customer email, when the last reply sent before it made the offer."""
    if not request.extracted:
        return None
    last = session.scalar(
        select(ReplyDraft)
        .where(
            ReplyDraft.tenant_id == request.tenant_id,
            ReplyDraft.request_id == request.id,
            ReplyDraft.status == "sent",
        )
        .order_by(ReplyDraft.created_at.desc())
        .limit(1)
    )
    if last is None or not any(end in (last.body or "") for end in OFFER_END.values()):
        return None
    message = session.scalar(
        select(RequestMessage)
        .where(
            RequestMessage.tenant_id == request.tenant_id,
            RequestMessage.request_id == request.id,
            RequestMessage.direction == "in",
            RequestMessage.has_text.is_(True),
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
        .limit(1)
    )
    return message if message is not None and message.id != last.message_id else None


def _request(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, lock: bool = False
) -> Request | None:
    query = select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    return session.scalar(query.with_for_update() if lock else query)
