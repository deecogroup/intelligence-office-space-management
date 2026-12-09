"""The staff help assistant (DC-85): answers a follow-up question about a fix guide.

The model only picks a guide id from the list the staff app sends; it writes no text and
changes nothing, and the app shows the guide (it holds the steps in English and Vietnamese).
Only the question, the guide list and the open guide's id reach the model
(`llm.answer_help`). When the AI is unavailable the app shows a fixed line, not an error.

To spend few tokens: an answer already saved for the same question and guide list is
returned without an AI call (`help_questions`; only a hash of the question is kept), and a
staff user can send `help_questions_per_day` new questions to the AI per day.
"""

import hashlib
import re
import unicodedata
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.modules.channels import llm
from deeco.modules.channels.models import HelpQuestion
from deeco.modules.channels.schemas import HelpAnswer, HelpGuideRef


def question_key(question: str, guide_ids: Sequence[str]) -> str:
    """A hash of the question, ignoring case, accents, punctuation and spacing, and of the
    guide ids, so a changed guide list never reuses an old answer."""
    plain = unicodedata.normalize("NFD", question.replace("đ", "d").replace("Đ", "D"))
    plain = "".join(c for c in plain if unicodedata.category(c) != "Mn").casefold()
    words = " ".join(re.findall(r"[a-z0-9]+", plain))
    raw = words + "|" + ",".join(sorted(guide_ids))
    return hashlib.sha256(raw.encode()).hexdigest()


def ask(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    actor: str,
    question: str,
    guide_id: str | None,
    guides: Sequence[HelpGuideRef],
    settings: Settings,
) -> HelpAnswer:
    ids = {g.id for g in guides}
    key = question_key(question, list(ids))

    saved = session.execute(
        select(HelpQuestion.guide_id)
        .where(HelpQuestion.tenant_id == tenant_id, HelpQuestion.question_key == key)
        .order_by(HelpQuestion.created_at.desc())
        .limit(1)
    ).first()
    if saved is not None:
        return HelpAnswer(guide_id=saved[0] if saved[0] in ids else None, ai_available=True)

    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    used = session.scalar(
        select(func.count())
        .select_from(HelpQuestion)
        .where(
            HelpQuestion.tenant_id == tenant_id,
            HelpQuestion.created_by == actor,
            HelpQuestion.created_at >= start,
        )
    )
    if (used or 0) >= settings.help_questions_per_day:
        return HelpAnswer(guide_id=None, ai_available=True, limited=True)

    try:
        out = llm.answer_help(
            session,
            llm.LlmContext(tenant_id=tenant_id),
            question=question,
            guide_id=guide_id,
            guides=[(g.id, g.title, g.why) for g in guides],
            settings=settings,
        )
    except llm.LlmError:
        session.commit()  # keeps the `llm_calls` row of the failed call
        return HelpAnswer(guide_id=None, ai_available=False)
    session.add(
        HelpQuestion(tenant_id=tenant_id, created_by=actor, question_key=key, guide_id=out.guide_id)
    )
    session.commit()
    return HelpAnswer(guide_id=out.guide_id, ai_available=True)
