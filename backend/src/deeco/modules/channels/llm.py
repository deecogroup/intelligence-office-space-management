"""The only place that talks to Claude (#41).

`call_structured` is the shared core: one request with a single forced tool, a timeout,
retries for timeouts, rate limits and server errors, one retry for an answer that fails
validation, and one `llm_calls` row per call. Task functions (`analyze_request`, later
`draft_reply`) build the prompt, call it and return validated objects.

The AI reads and suggests; it never writes data. The tool has no side effects, so a hostile
email can at worst produce a wrong label that staff see and fix. Logs and `llm_calls` hold
ids, counts and short codes only, never prompt, email or answer text.
"""

import logging
import random
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any, Literal, Protocol

import anthropic
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.modules.channels import analysis, replies
from deeco.modules.channels.analysis import AnalyzeOutput, RequestAnalysis
from deeco.modules.channels.models import LlmCall
from deeco.modules.channels.quoting import strip_quoted
from deeco.modules.channels.replies import DraftOutput, ReplyLanguage, ReplyView

logger = logging.getLogger("deeco.channels.llm")

PROMPTS = Path(__file__).parent / "prompts"

# Waits before the second and third attempt, in seconds (jitter is added).
BACKOFF_SECONDS = (2.0, 6.0)
# Room for the longest answer: an email that lists several vehicles gets each one's details
# plus both summaries, which went past 1024 with three vehicles (every attempt cut off,
# `max_tokens`, so nothing was read). Models that always think (Claude Opus 5.5) count their
# thinking in it too, so there is room for that as well. Only the tokens used are billed.
MAX_TOKENS = 16_000

# Input limits (#41): the latest message up to 8,000 characters, up to 3 earlier messages
# of the thread, shortened.
BODY_LIMIT = 8000
THREAD_MESSAGES = 3
THREAD_MESSAGE_LIMIT = 1000


# Errors


class LlmError(Exception):
    """`llm.py` gave up. `reason` is the request's `status_reason` (#38) the caller sets
    with `not_labelled`; `error_type` is the short code in `llm_calls`."""

    reason: str = "ai_timeout"

    def __init__(self, error_type: str) -> None:
        super().__init__(error_type)
        self.error_type = error_type


class LlmUnavailable(LlmError):
    """No usable answer: timeouts, rate limits, server or client errors, or no API key."""

    reason = "ai_timeout"


class LlmInvalidOutput(LlmError):
    """The model answered twice, and neither answer passed validation."""

    reason = "ai_invalid"


# Transport: the Anthropic client, or a mock with the same `create` shape.


class Transport(Protocol):
    def create(self, **params: Any) -> Any:
        """`messages.create`: returns an object with `content`, `stop_reason`, `usage`."""


class AnthropicTransport:
    def __init__(self, api_key: str, timeout: float) -> None:
        # Retries are ours (counted and logged per call), so the SDK does none.
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=timeout)

    def create(self, **params: Any) -> Any:
        return self._client.messages.create(**params)


@cache
def _anthropic_transport(api_key: str, timeout: float) -> AnthropicTransport:
    return AnthropicTransport(api_key, timeout)


def default_transport(settings: Settings) -> Transport:
    if settings.mock_llm:
        from deeco.modules.channels.mock_llm import MockTransport

        return MockTransport()
    if settings.anthropic_api_key is None or not settings.anthropic_api_key.get_secret_value():
        raise LlmUnavailable("no_api_key")
    return _anthropic_transport(
        settings.anthropic_api_key.get_secret_value(), settings.llm_timeout_seconds
    )


# Core


@dataclass(frozen=True)
class LlmContext:
    """Who the call is for. Used only for the log row."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, usage: Any) -> None:
        if usage is None:
            return
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0


@dataclass
class StructuredResult[T: BaseModel]:
    output: T
    raw: dict
    model: str
    prompt_version: str
    attempts: int
    usage: Usage
    log: LlmCall | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict

    def param(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "strict": True,
        }


def call_structured[T: BaseModel](
    session: Session | None,
    *,
    task: str,
    system: str,
    messages: list[dict],
    tool: Tool,
    output_type: type[T],
    ctx: LlmContext,
    prompt_version: str,
    settings: Settings,
    model: str | None = None,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    validation_context: dict | None = None,
) -> StructuredResult[T]:
    """One structured call that answers through `tool`; returns the validated tool input.

    Up to `llm_max_attempts` attempts for timeouts, rate limits (429), server errors and
    connection failures, with waits of about 2 s and 6 s; client errors are not retried.
    An answer that fails validation (`output_type`, with `validation_context`) gets one
    more attempt. When the call gives up it raises
    `LlmUnavailable` or `LlmInvalidOutput`. Either way one `llm_calls` row is added to
    `session` (flushed, not committed: the caller owns the transaction).
    """
    model = model or settings.llm_model
    usage = Usage()
    attempts = transient_failures = invalid_answers = 0
    started = time.monotonic()
    params = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        # Stable first, so a long system prompt can be cached between calls.
        "system": [
            {
                "type": "text",
                "text": system + _tool_instruction(model, tool.name),
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": messages,
        "tools": [tool.param()],
        # No `temperature`: Claude Haiku 5.5 rejects non-default sampling.
        "tool_choice": _tool_choice(model, tool.name),
    }

    def finish(status: str, error_type: str | None) -> LlmCall | None:
        latency_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "llm call task=%s tenant=%s request=%s status=%s error=%s attempts=%s "
            "tokens_in=%s tokens_out=%s latency_ms=%s",
            task,
            ctx.tenant_id,
            ctx.request_id,
            status,
            error_type,
            attempts,
            usage.input_tokens,
            usage.output_tokens,
            latency_ms,
        )
        if session is None:
            return None
        row = LlmCall(
            tenant_id=ctx.tenant_id,
            request_id=ctx.request_id,
            message_id=ctx.message_id,
            task=task,
            model=model,
            prompt_version=prompt_version,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            latency_ms=latency_ms,
            attempts=attempts,
            status=status,
            error_type=error_type,
        )
        session.add(row)
        session.flush()
        return row

    while True:
        attempts += 1
        try:
            if transport is None:
                transport = default_transport(settings)
            response = transport.create(**params)
        except LlmUnavailable as exc:
            finish("error", exc.error_type)
            raise
        except anthropic.APIError as exc:
            error_type, retryable = _classify(exc)
            transient_failures += 1
            if retryable and transient_failures < settings.llm_max_attempts:
                sleep(_backoff(transient_failures))
                continue
            finish("error", error_type)
            raise LlmUnavailable(error_type) from None

        usage.add(getattr(response, "usage", None))
        # The model that answered, as the API reports it ("mock" for the mock).
        model = getattr(response, "model", None) or model
        raw, problem = _tool_input(response, tool.name)
        if problem is None:
            try:
                output = output_type.model_validate(raw, context=validation_context)
            except ValidationError:
                problem = "schema"
            else:
                row = finish("ok", None)
                return StructuredResult(
                    output=output,
                    raw=raw,
                    model=model,
                    prompt_version=prompt_version,
                    attempts=attempts,
                    usage=usage,
                    log=row,
                )
        invalid_answers += 1
        if invalid_answers < 2:
            continue
        finish("invalid", problem)
        raise LlmInvalidOutput(problem)


def _forces_tool(model: str) -> bool:
    """Whether the call may force the tool. Claude Opus 5.5 (and Sonnet 5.5, Fable 5.1 and
    later) refuse a forced `tool_choice` with a 400 (DC-41: every staging call failed after
    the switch to Opus). Haiku still takes it; any other model, a new one included, gets
    `auto`, which every model takes, and the system prompt names the tool. `strict` keeps the
    input to the schema either way, and an answer without the tool call is tried once more.
    """
    return not model.startswith("claude-") or model.startswith("claude-haiku-")


def _tool_choice(model: str, tool_name: str) -> dict:
    if _forces_tool(model):
        return {"type": "tool", "name": tool_name}
    return {"type": "auto", "disable_parallel_tool_use": True}


def _tool_instruction(model: str, tool_name: str) -> str:
    if _forces_tool(model):
        return ""
    return f"\n\nGive your answer by calling the `{tool_name}` tool once. Write no other text."


def _classify(exc: anthropic.APIError) -> tuple[str, bool]:
    """A short code for the log, and whether another attempt may help."""
    if isinstance(exc, anthropic.APITimeoutError):
        return "timeout", True
    if isinstance(exc, anthropic.APIConnectionError):
        return "connection", True
    if isinstance(exc, anthropic.RateLimitError):
        return "rate_limited", True
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code == 529:
            return "overloaded", True
        if exc.status_code >= 500:
            return "server_error", True
        return f"client_error_{exc.status_code}", False
    return "api_error", False


def _backoff(failures: int) -> float:
    base = BACKOFF_SECONDS[min(failures, len(BACKOFF_SECONDS)) - 1]
    return base * random.uniform(0.75, 1.25)


def _tool_input(response: Any, tool_name: str) -> tuple[dict, str | None]:
    stop_reason = getattr(response, "stop_reason", None)
    if stop_reason == "refusal":
        return {}, "refusal"
    if stop_reason == "max_tokens":
        return {}, "max_tokens"
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == tool_name:
            data = getattr(block, "input", None)
            return (data, None) if isinstance(data, dict) else ({}, "schema")
    return {}, "no_tool_call"


# analyze_request (US-03, US-04, US-06)

_VEHICLE_KINDS = list(analysis.VehicleKind.__args__)  # type: ignore[attr-defined]

ANALYZE_TASK = "analyze_request"
ANALYZE_PROMPT_VERSION = "analyze_request.v8"


@cache
def _prompt(version: str) -> str:
    return (PROMPTS / f"{version}.md").read_text(encoding="utf-8")


def _nullable(schema: dict) -> dict:
    """`schema` or null. An enum is written as `anyOf`: strict tool use rejects a type list
    with an enum (`{"type": ["string", "null"], "enum": [...]}` returns a 400)."""
    if "enum" in schema:
        return {"anyOf": [schema, {"type": "null"}]}
    return {**schema, "type": [schema["type"], "null"]}


_TEXT = {"type": "string"}
ANALYZE_TOOL = Tool(
    name="record_request",
    description=(
        "Record the type, a short summary and the details of one customer email to "
        "BeBee's parking office. Use null for anything the email does not say."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": [
            "type",
            "summary",
            "summary_en",
            "language",
            "vehicle_type",
            "vehicle_owner_text",
            "owner_email_text",
            "owner_is_sender",
            "vehicle_model_text",
            "plate_text",
            "start_date_text",
            "end_date_text",
            "relative_start_date",
            "relative_end_date",
            "notice_number",
            "missing_fields",
            "unclear",
            "vehicle_counts",
            "vehicles",
            "withdrawn",
        ],
        "properties": {
            "type": {"type": "string", "enum": list(analysis.REQUEST_TYPES)},
            "summary": {
                "type": "string",
                "description": "In the customer's language, at most 300 characters.",
            },
            "summary_en": {"type": "string", "description": "English, at most 200 characters."},
            "language": {"type": "string", "enum": ["vi", "en", "other"]},
            "vehicle_type": _nullable({"type": "string", "enum": _VEHICLE_KINDS}),
            "vehicle_owner_text": _nullable(_TEXT),
            "owner_email_text": _nullable(_TEXT),
            "owner_is_sender": {"type": "boolean"},
            "vehicle_model_text": _nullable(_TEXT),
            "plate_text": _nullable(_TEXT),
            "start_date_text": _nullable(_TEXT),
            "end_date_text": _nullable(_TEXT),
            "relative_start_date": _nullable(
                {"type": "string", "description": "YYYY-MM-DD, relative dates only."}
            ),
            "relative_end_date": _nullable(
                {"type": "string", "description": "YYYY-MM-DD, relative dates only."}
            ),
            "notice_number": _nullable(_TEXT),
            "missing_fields": {
                "type": "array",
                "items": {"type": "string", "enum": list(analysis.FIELDS)},
            },
            "unclear": {"type": "boolean"},
            "withdrawn": {
                "type": "boolean",
                "description": "The latest email takes back the request in the thread.",
            },
            "vehicle_counts": {
                "type": "array",
                "description": "How many vehicles of each type, only when the email says.",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["vehicle_type", "count", "count_text"],
                    "properties": {
                        "vehicle_type": {"type": "string", "enum": _VEHICLE_KINDS},
                        "count": {"type": "integer"},
                        "count_text": _TEXT,
                    },
                },
            },
            "vehicles": {
                "type": "array",
                "description": "Each vehicle's details, only when the email gives several.",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "vehicle_type",
                        "vehicle_owner_text",
                        "owner_email_text",
                        "owner_is_sender",
                        "vehicle_model_text",
                        "plate_text",
                    ],
                    "properties": {
                        "vehicle_type": _nullable({"type": "string", "enum": _VEHICLE_KINDS}),
                        "vehicle_owner_text": _nullable(_TEXT),
                        "owner_email_text": _nullable(_TEXT),
                        "owner_is_sender": {"type": "boolean"},
                        "vehicle_model_text": _nullable(_TEXT),
                        "plate_text": _nullable(_TEXT),
                    },
                },
            },
        },
    },
)


@dataclass(frozen=True)
class PriorMessage:
    """An earlier message of the thread, oldest first. Text only: no names or addresses."""

    direction: Literal["in", "out"]
    text: str


def analyze_request(
    session: Session | None,
    ctx: LlmContext,
    *,
    subject: str | None,
    body: str,
    thread_context: Sequence[PriorMessage] = (),
    today: date,
    settings: Settings,
    fixed_type: analysis.RequestType | None = None,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RequestAnalysis:
    """Label one request and pull out its details (#41 schema), then run the code checks.

    Pass the latest customer message's subject and text; never the sender's name, address or
    member data. A message with no text must not be sent here (US-01: `no_text`).
    `fixed_type` is a type staff set (US-03 relabel): the model extracts the details for that
    type and its own label is ignored. Raises `LlmUnavailable` or `LlmInvalidOutput` when the
    call gives up.
    """
    user_text, source_text = build_input(subject, body, thread_context, today, fixed_type)
    result = call_structured(
        session,
        task=ANALYZE_TASK,
        system=_prompt(ANALYZE_PROMPT_VERSION),
        messages=[{"role": "user", "content": user_text}],
        tool=ANALYZE_TOOL,
        output_type=AnalyzeOutput,
        ctx=ctx,
        prompt_version=ANALYZE_PROMPT_VERSION,
        settings=settings,
        model=settings.llm_model_analyze_request,
        transport=transport,
        sleep=sleep,
    )
    output = result.output
    if fixed_type is not None:
        output = output.model_copy(update={"type": fixed_type})
    if output.withdrawn and not thread_context:
        # US-31: only a reply can take a request back; a first email that says "cancel" is
        # a request of its own (`cancel_space`).
        output = output.model_copy(update={"withdrawn": False})
    if (
        output.withdrawn
        and output.type == "cancel_space"
        and (output.end_date_text or output.relative_end_date)
    ):
        # A cancellation's reply that gives the date the space stops goes on with the
        # cancellation; it does not take it back ("hủy giúp em từ 01/01" read as withdrawn).
        output = output.model_copy(update={"withdrawn": False})
    extracted = analysis.check(output, source_text, today)
    if result.log is not None:
        result.log.not_found_count = len(extracted.not_found)
        session.flush()  # type: ignore[union-attr]
    if extracted.not_found:
        logger.info(
            "llm grounding removed fields request=%s fields=%s", ctx.request_id, extracted.not_found
        )
    return RequestAnalysis(
        type=output.type,
        language=output.language,
        summary=analysis.clip(output.summary, analysis.SUMMARY_MAX),
        summary_en=analysis.clip(output.summary_en, analysis.SUMMARY_EN_MAX),
        extracted=extracted,
        raw=result.raw,
        model=result.model,
        prompt_version=result.prompt_version,
    )


# draft_reply (US-04; later US-06, US-07, US-13)

DRAFT_TASK = "draft_reply"
DRAFT_PROMPT_VERSION = "draft_reply.v3"

DRAFT_TOOL = Tool(
    name="write_reply",
    description=(
        "Write the reply to the customer. Use {{name}} placeholders for "
        "every value; write no digits."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["body"],
        "properties": {
            "body": {
                "type": "string",
                "description": "The whole reply: greeting, text and sign-off.",
            }
        },
    },
)


@dataclass(frozen=True)
class DraftResult:
    # The model's text with placeholders, and the text with values filled in by code.
    template: str
    body: str
    raw: dict
    model: str
    prompt_version: str


def draft_reply(
    session: Session | None,
    ctx: LlmContext,
    view: ReplyView,
    *,
    facts: dict[str, str],
    language: ReplyLanguage,
    instruction: str,
    settings: Settings,
    required: Sequence[str] = (),
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> DraftResult:
    """Draft reply text in `language` (vi or en) from data code gives it (#41).

    The model sees the request type, the English summary, the missing fields and the names
    of the placeholders it may use; never their values, the customer's name or address.
    Code fills the placeholders (`replies.fill`). An answer with a digit outside a
    placeholder, an unknown placeholder, or a `required` one left out (US-06: the list of
    missing details) fails validation. Raises `LlmUnavailable` or
    `LlmInvalidOutput` when the call gives up.
    """
    if language not in replies.REPLY_LANGUAGES:
        raise ValueError(f"Drafts are written in vi or en, not {language}")
    if set(view.placeholders) - set(facts):
        raise ValueError("Every placeholder offered to the model needs a value.")
    if set(required) - set(view.placeholders):
        raise ValueError("A required placeholder must be offered to the model.")
    result = call_structured(
        session,
        task=DRAFT_TASK,
        system=_prompt(DRAFT_PROMPT_VERSION),
        messages=[{"role": "user", "content": build_draft_input(view, language, instruction)}],
        tool=DRAFT_TOOL,
        output_type=DraftOutput,
        ctx=ctx,
        prompt_version=DRAFT_PROMPT_VERSION,
        settings=settings,
        model=settings.llm_model_draft_reply,
        transport=transport,
        sleep=sleep,
        validation_context={"placeholders": view.placeholders, "required": list(required)},
    )
    template = result.output.body
    return DraftResult(
        template=template,
        body=replies.fill(template, facts),
        raw=result.raw,
        model=result.model,
        prompt_version=result.prompt_version,
    )


# read_hold_answer (US-24 #70)

HOLD_ANSWER_TASK = "read_hold_answer"
HOLD_ANSWER_PROMPT_VERSION = "read_hold_answer.v1"
# A confirmation is short; more than this is cut (the answer is near the top).
HOLD_ANSWER_LIMIT = 2000

HOLD_ANSWER_TOOL = Tool(
    name="record_hold_answer",
    description="Record what the customer's email says about the spaces held for them.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["answer"],
        "properties": {
            "answer": {
                "type": "string",
                "enum": ["confirm", "decline", "unclear"],
                "description": "confirm, decline, or unclear when in any doubt.",
            }
        },
    },
)


class HoldAnswerOutput(BaseModel):
    answer: Literal["confirm", "decline", "unclear"]


def read_hold_answer(
    session: Session | None,
    ctx: LlmContext,
    *,
    subject: str | None,
    body: str,
    settings: Settings,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Whether the customer's reply confirms the spaces held for them (US-24): `confirm`,
    `decline` or `unclear`. A suggestion: code uses `confirm` to let staff approve, and
    staff can always mark the answer themselves. The model sees only the reply's new text
    (quoted history cut), no name or address. Raises `LlmUnavailable` or
    `LlmInvalidOutput` when the call gives up."""
    latest = strip_quoted(body)[:HOLD_ANSWER_LIMIT]
    content = (
        f"<email>\n<subject>{_escape(subject or '')}</subject>\n<body>\n{_escape(latest)}\n"
        "</body>\n</email>\n\nRecord the answer with the record_hold_answer tool."
    )
    result = call_structured(
        session,
        task=HOLD_ANSWER_TASK,
        system=_prompt(HOLD_ANSWER_PROMPT_VERSION),
        messages=[{"role": "user", "content": content}],
        tool=HOLD_ANSWER_TOOL,
        output_type=HoldAnswerOutput,
        ctx=ctx,
        prompt_version=HOLD_ANSWER_PROMPT_VERSION,
        settings=settings,
        transport=transport,
        sleep=sleep,
    )
    return result.output.answer


# read_remaining_answer (DC-100)

REMAINING_ANSWER_TASK = "read_remaining_answer"
REMAINING_ANSWER_PROMPT_VERSION = "read_remaining_answer.v1"

REMAINING_ANSWER_TOOL = Tool(
    name="record_remaining_answer",
    description="Record whether the customer wants to register the spaces left first.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["answer"],
        "properties": {
            "answer": {
                "type": "string",
                "enum": ["accept", "decline", "unclear"],
                "description": "accept, decline, or unclear when in any doubt.",
            }
        },
    },
)


class RemainingAnswerOutput(BaseModel):
    answer: Literal["accept", "decline", "unclear"]


def read_remaining_answer(
    session: Session | None,
    ctx: LlmContext,
    *,
    subject: str | None,
    body: str,
    settings: Settings,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Whether the customer agrees to register only the spaces their company has left
    (`remaining.py`): `accept`, `decline` or `unclear`. The model sees only the reply's new
    text, no name or address. Raises like `read_hold_answer`."""
    latest = strip_quoted(body)[:HOLD_ANSWER_LIMIT]
    content = (
        f"<email>\n<subject>{_escape(subject or '')}</subject>\n<body>\n{_escape(latest)}\n"
        "</body>\n</email>\n\nRecord the answer with the record_remaining_answer tool."
    )
    result = call_structured(
        session,
        task=REMAINING_ANSWER_TASK,
        system=_prompt(REMAINING_ANSWER_PROMPT_VERSION),
        messages=[{"role": "user", "content": content}],
        tool=REMAINING_ANSWER_TOOL,
        output_type=RemainingAnswerOutput,
        ctx=ctx,
        prompt_version=REMAINING_ANSWER_PROMPT_VERSION,
        settings=settings,
        transport=transport,
        sleep=sleep,
    )
    return result.output.answer


# read_attachment (US-32 #99)

ATTACHMENT_TASK = "read_attachment"
ATTACHMENT_PROMPT_VERSION = "read_attachment.v2"

ATTACHMENT_TOOL = Tool(
    name="record_attachment",
    description=(
        "Record every vehicle an attached file shows: owner name, plate, start date, brand "
        "and type, as the file writes them. Use null for anything it does not show."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["rows"],
        "properties": {
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "owner_name_text",
                        "plate_text",
                        "start_date_text",
                        "brand_text",
                        "vehicle_type",
                    ],
                    "properties": {
                        "owner_name_text": _nullable(_TEXT),
                        "plate_text": _nullable(_TEXT),
                        "start_date_text": _nullable(_TEXT),
                        "brand_text": _nullable(_TEXT),
                        "vehicle_type": _nullable({"type": "string", "enum": _VEHICLE_KINDS}),
                    },
                },
            }
        },
    },
)


class AttachmentRowOutput(BaseModel):
    owner_name_text: str | None = None
    plate_text: str | None = None
    start_date_text: str | None = None
    brand_text: str | None = None
    vehicle_type: analysis.VehicleKind | None = None


class AttachmentOutput(BaseModel):
    rows: list[AttachmentRowOutput]


def read_attachment(
    session: Session | None,
    ctx: LlmContext,
    *,
    media_type: str,
    data: str,
    settings: Settings,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[AttachmentRowOutput]:
    """The vehicles a customer's image or PDF shows (US-32), as the file writes them.
    `data` is the file in base64; `media_type` is `image/png`, `image/jpeg` or
    `application/pdf`. Suggestions only: code checks every plate and date, and staff decide
    whether the rows are used. The model sees the file only, never the email, a name or an
    address from our data. Raises `LlmUnavailable` or `LlmInvalidOutput`."""
    block_type = "document" if media_type == "application/pdf" else "image"
    content = [
        {"type": block_type, "source": {"type": "base64", "media_type": media_type, "data": data}},
        {"type": "text", "text": "Record the vehicles with the record_attachment tool."},
    ]
    if transport is None:
        transport = _attachment_transport(settings)
    result = call_structured(
        session,
        task=ATTACHMENT_TASK,
        system=_prompt(ATTACHMENT_PROMPT_VERSION),
        messages=[{"role": "user", "content": content}],
        tool=ATTACHMENT_TOOL,
        output_type=AttachmentOutput,
        ctx=ctx,
        prompt_version=ATTACHMENT_PROMPT_VERSION,
        settings=settings,
        model=settings.llm_model_read_attachment,
        transport=transport,
        sleep=sleep,
    )
    return result.output.rows


def _attachment_transport(settings: Settings) -> Transport:
    """A file takes longer to read than an email: its own timeout."""
    if settings.mock_llm:
        return default_transport(settings)
    if settings.anthropic_api_key is None or not settings.anthropic_api_key.get_secret_value():
        raise LlmUnavailable("no_api_key")
    return _anthropic_transport(
        settings.anthropic_api_key.get_secret_value(),
        settings.llm_timeout_read_attachment_seconds,
    )


# answer_help (DC-85)

HELP_TASK = "answer_help"
HELP_PROMPT_VERSION = "help_assistant.v2"
HELP_QUESTION_LIMIT = 500

HELP_TOOL = Tool(
    name="pick_guide",
    description="Pick the guide that answers a staff member's question, or none.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["guide_id"],
        "properties": {
            "guide_id": {
                "type": ["string", "null"],
                "description": "An id from the guide list, or null when none fits.",
            },
        },
    },
)


class HelpOutput(BaseModel):
    guide_id: str | None = None


def answer_help(
    session: Session | None,
    ctx: LlmContext,
    *,
    question: str,
    guide_id: str | None,
    guides: Sequence[tuple[str, str, str]],
    settings: Settings,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> HelpOutput:
    """Which guide answers a staff member's question (DC-85). `guides` is the list the staff
    app sent as `(id, title, why)`; the answer is one of those ids or none, never text, so
    staff only ever read the guides the app already holds. The model sees the question,
    the guide list and the open guide's id, never a request, name or address. Raises
    `LlmUnavailable` or `LlmInvalidOutput` when the call gives up."""
    ids = {g[0] for g in guides}
    listing = "\n".join(f"- {_escape(i)}: {_escape(t)}. {_escape(w)}" for i, t, w in guides)
    opened = guide_id if guide_id in ids else "none"
    content = (
        f"<guide_open>{_escape(opened)}</guide_open>\n"
        f"<question>{_escape(question[:HELP_QUESTION_LIMIT])}</question>\n\n"
        "Pick the guide with the pick_guide tool."
    )
    result = call_structured(
        session,
        task=HELP_TASK,
        system=_prompt(HELP_PROMPT_VERSION) + listing,
        messages=[{"role": "user", "content": content}],
        tool=HELP_TOOL,
        output_type=HelpOutput,
        ctx=ctx,
        prompt_version=HELP_PROMPT_VERSION,
        settings=settings,
        model=settings.llm_model_answer_help,
        transport=transport,
        sleep=sleep,
    )
    picked = result.output.guide_id
    return HelpOutput(guide_id=picked if picked in ids else None)


def build_draft_input(view: ReplyView, language: ReplyLanguage, instruction: str) -> str:
    """The user message for `draft_reply`. The summary is the AI's own line about customer
    content, so it is escaped like customer text. Its numbers are hidden: the model copied
    quantities ("3 motorbike spaces") into replies, which validation refuses."""
    placeholders = "\n".join(
        f"{{{{{name}}}}}: {replies.PLACEHOLDERS[name]}" for name in view.placeholders
    )
    missing = ", ".join(view.missing_fields) or "none"
    request = (
        f"<request>\ntype: {view.request_type} ({replies.type_label(view.request_type)})\n"
        f"summary: {_escape(replies.hide_numbers(view.summary_en or ''))}\n"
        f"missing details: {missing}\n"
        f"spaces asked for: {view.spaces_asked}\n</request>"
    )
    return "\n\n".join(
        [
            request,
            f"<placeholders>\n{placeholders}\n</placeholders>",
            f"<language>{language}</language>",
            f"Task: {instruction}",
            f"Write the reply in {replies.LANGUAGE_NAMES[language]} with the write_reply tool.",
        ]
    )


# Input


def build_input(
    subject: str | None,
    body: str,
    thread_context: Sequence[PriorMessage],
    today: date,
    fixed_type: str | None = None,
) -> tuple[str, str]:
    """The user message for the model, and the text grounding checks values against
    (exactly what the model saw, without the markup)."""
    latest = strip_quoted(body)[:BODY_LIMIT]
    prior = [
        (m.direction, strip_quoted(m.text)[:THREAD_MESSAGE_LIMIT])
        for m in list(thread_context)[-THREAD_MESSAGES:]
    ]
    parts = [f"<today>{today.isoformat()}</today>"]
    if prior:
        rendered = "\n".join(
            f'<message from="{"customer" if d == "in" else "bebee"}">\n{_escape(t)}\n</message>'
            for d, t in prior
        )
        parts.append(f"<thread>\n{rendered}\n</thread>")
    parts.append(
        f"<email>\n<subject>{_escape(subject or '')}</subject>\n<body>\n{_escape(latest)}\n"
        "</body>\n</email>"
    )
    if fixed_type is not None:
        # Our own text, outside the customer delimiters.
        parts.append(
            f"BeBee staff have checked this email and set its type to {fixed_type}. Use "
            "that type and record the details that type needs."
        )
    parts.append("Record this email with the record_request tool.")
    source_text = "\n".join([subject or "", latest, *(t for _, t in prior)])
    return "\n\n".join(parts), source_text


def _escape(text: str) -> str:
    """Keep customer text from closing our delimiters."""
    return text.replace("<", "‹").replace(">", "›")
