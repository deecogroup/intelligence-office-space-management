"""Find the rooms on a floor plan with Claude (DC-76). Suggestions only: nothing is saved here.

Staff press "Detect rooms"; the plan image goes to Claude, which answers with a JSON list of
rooms (label, kind, printed area, outline). Code checks every suggestion (3 to 50 points on
the plan, a real area, a sensible label) and drops the rest. Staff then keep, change or
discard each one on the page, and only a room they save exists (`service.add_room`).

The plan holds no personal data. Logs and `offices_llm_calls` keep ids, counts and error
codes, never the image or the labels read from it. Text printed on a plan is treated as data.
"""

import base64
import io
import json
import logging
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any, Protocol

import anthropic
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.modules.offices import service
from deeco.modules.offices.models import OfficeLlmCall, Room
from deeco.modules.offices.schemas import (
    AREA_MAX,
    NAME_MAX,
    OUTLINE_MAX_POINTS,
    OUTLINE_MIN_POINTS,
    DetectRoomsResult,
    RoomKind,
    RoomSuggestion,
)

logger = logging.getLogger("deeco.offices.detection")

TASK = "detect_rooms"
PROMPT_VERSION = "detect_rooms.v2"
PROMPT = Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md"
MAX_TOKENS = 16_000
# Claude reads images up to about this many pixels on the long side; a larger plan is
# shrunk first, which keeps the request small. Outlines are fractions, so they still fit.
IMAGE_LONG_SIDE = 1568
IMAGE_MAX_BYTES = 4_500_000
MAX_ROOMS = 100
# A desk count above this is a misread, not a room.
MAX_DESKS = 1000
# A point slightly off the image (a wall drawn on the edge) is moved onto it; further off,
# the room is dropped.
EDGE_SLACK = 0.02
# Smaller than this share of the plan is a speck, not a room.
MIN_ROOM_SHARE = 0.0005
# Refusals are retried on another model chosen by the API (server-side fallback, beta).
FALLBACK_BETA = "server-side-fallback-2026-07-01"

KINDS = {"private_office": RoomKind.private_office, "cowork": RoomKind.cowork}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "rooms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": ["private_office", "cowork", "meeting_room", "unknown"],
                    },
                    "area_m2": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                    "desks": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "outline": {
                        "type": "array",
                        "items": {"type": "array", "items": {"type": "number"}},
                    },
                },
                "required": ["label", "kind", "area_m2", "desks", "outline"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["rooms"],
    "additionalProperties": False,
}


class DetectionFailed(BusinessRuleError):
    """No suggestions: the page shows the message and staff draw the rooms themselves."""

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type


MESSAGES = {
    "no_api_key": "Room detection is not set up on this server. Draw the rooms yourself.",
    "unavailable": "The AI did not answer. Try again in a minute, or draw the rooms yourself.",
    "refusal": "The AI could not read this plan. Draw the rooms yourself.",
    "invalid": "The AI's answer could not be used. Try again, or draw the rooms yourself.",
}


# Transport: the Anthropic client, or the mock with the same `create` shape.


class Transport(Protocol):
    def create(self, **params: Any) -> Any:
        """`beta.messages.create`: an object with `content`, `stop_reason`, `usage`, `model`."""


class AnthropicTransport:
    def __init__(self, api_key: str, timeout: float) -> None:
        # The SDK retries timeouts, rate limits and server errors twice with backoff.
        self._client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=2)

    def create(self, **params: Any) -> Any:
        return self._client.beta.messages.create(**params)


@cache
def _anthropic_transport(api_key: str, timeout: float) -> AnthropicTransport:
    return AnthropicTransport(api_key, timeout)


def default_transport(settings: Settings) -> Transport:
    if settings.mock_llm:
        return MockTransport()
    key = settings.anthropic_api_key
    if key is None or not key.get_secret_value():
        raise DetectionFailed("no_api_key", MESSAGES["no_api_key"])
    return _anthropic_transport(key.get_secret_value(), settings.llm_timeout_detect_rooms_seconds)


@dataclass
class _Block:
    type: str
    text: str


@dataclass
class _Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class _Response:
    content: list[_Block]
    stop_reason: str = "end_turn"
    model: str = "mock"
    usage: Any = None


class MockTransport:
    """`MOCK_LLM=1`: two fixed rooms, so the page can be tried without a key."""

    ROOMS = [
        {
            "label": "Mock 1",
            "kind": "private_office",
            "area_m2": 24,
            "desks": 4,
            "outline": [[0.05, 0.1], [0.3, 0.1], [0.3, 0.45], [0.05, 0.45]],
        },
        {
            "label": "Mock 2",
            "kind": "cowork",
            "area_m2": None,
            "desks": None,
            "outline": [[0.35, 0.1], [0.9, 0.1], [0.9, 0.45], [0.35, 0.45]],
        },
    ]

    def create(self, **params: Any) -> _Response:
        return _Response(
            content=[_Block("text", json.dumps({"rooms": self.ROOMS}))], usage=_Usage()
        )


# Detection


def detect_rooms(
    session: Session,
    tenant_id: uuid.UUID,
    floor_id: uuid.UUID,
    actor: str,
    settings: Settings,
    *,
    transport: Transport | None = None,
) -> DetectRoomsResult:
    """Ask Claude for the rooms on the floor's plan; return checked suggestions.

    Raises `DetectionFailed` (422 with a message for staff) when there is no answer to use,
    and `NotFoundError` when the floor or its plan is missing. Writes one `offices_llm_calls`
    row and commits it; no room is created or changed.
    """
    data, _content_type = service.get_plan(session, tenant_id, floor_id)
    model = settings.llm_model_detect_rooms
    started = time.monotonic()
    usage = _Usage()

    def log(status: str, error_type: str | None, found: int = 0, dropped: int = 0) -> None:
        latency_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "detect rooms tenant=%s floor=%s status=%s error=%s found=%d dropped=%d "
            "tokens_in=%d tokens_out=%d latency_ms=%d",
            tenant_id,
            floor_id,
            status,
            error_type,
            found,
            dropped,
            usage.input_tokens,
            usage.output_tokens,
            latency_ms,
        )
        session.add(
            OfficeLlmCall(
                tenant_id=tenant_id,
                floor_id=floor_id,
                task=TASK,
                model=model,
                prompt_version=PROMPT_VERSION,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=latency_ms,
                status=status,
                error_type=error_type,
                rooms_found=found,
                rooms_dropped=dropped,
                created_by=actor,
            )
        )
        session.commit()

    try:
        transport = transport or default_transport(settings)
        response = transport.create(**_request(model, data))
    except DetectionFailed as exc:
        log("error", exc.error_type)
        raise
    except anthropic.APIError as exc:
        log("error", _error_type(exc))
        raise DetectionFailed("unavailable", MESSAGES["unavailable"]) from None

    model = getattr(response, "model", None) or model
    got = getattr(response, "usage", None)
    usage.input_tokens = getattr(got, "input_tokens", 0) or 0
    usage.output_tokens = getattr(got, "output_tokens", 0) or 0
    stop_reason = getattr(response, "stop_reason", None)
    if stop_reason == "refusal":
        log("refused", "refusal")
        raise DetectionFailed("refusal", MESSAGES["refusal"])
    try:
        rooms = _answer(response)
    except ValueError:
        log("invalid", "max_tokens" if stop_reason == "max_tokens" else "schema")
        raise DetectionFailed("invalid", MESSAGES["invalid"]) from None

    names = _room_names(session, tenant_id, floor_id)
    per_seat = settings.offices_m2_per_seat
    suggestions = [s for s in (_suggestion(r, names, per_seat) for r in rooms[:MAX_ROOMS]) if s]
    dropped = len(rooms) - len(suggestions)
    log("ok", None, found=len(suggestions), dropped=dropped)
    return DetectRoomsResult(rooms=suggestions, dropped=dropped, model=model)


def _request(model: str, plan: bytes) -> dict:
    media_type, image = prepare_image(plan)
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
        "system": PROMPT.read_text(encoding="utf-8"),
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": media_type, "data": image},
                    },
                    {"type": "text", "text": "Find the rooms that can be leased on this plan."},
                ],
            }
        ],
        "output_config": {
            "effort": "medium",
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
    }


def prepare_image(plan: bytes) -> tuple[str, str]:
    """The plan as base64 for the API: flattened on white, at most 1568 pixels on the long
    side, PNG (sharp lines) or JPEG when the PNG would be too large."""
    with Image.open(io.BytesIO(plan)) as source:
        image = source.convert("RGBA")
        image.thumbnail((IMAGE_LONG_SIDE, IMAGE_LONG_SIDE))
        flat = Image.new("RGB", image.size, "white")
        flat.paste(image, mask=image.getchannel("A"))
    buffer = io.BytesIO()
    flat.save(buffer, format="PNG", optimize=True)
    media_type = "image/png"
    if buffer.tell() > IMAGE_MAX_BYTES:
        buffer = io.BytesIO()
        flat.save(buffer, format="JPEG", quality=85)
        media_type = "image/jpeg"
    return media_type, base64.standard_b64encode(buffer.getvalue()).decode("ascii")


def _answer(response: Any) -> list[dict]:
    """The rooms list from the JSON answer; ValueError when there is none."""
    text = next(
        (b.text for b in getattr(response, "content", None) or [] if b.type == "text"), None
    )
    if not text:
        raise ValueError("no text")
    data = json.loads(text)
    rooms = data.get("rooms") if isinstance(data, dict) else None
    if not isinstance(rooms, list):
        raise ValueError("no rooms")
    return [r for r in rooms if isinstance(r, dict)]


def _suggestion(
    room: dict, names: dict[str, uuid.UUID], m2_per_seat: Decimal
) -> RoomSuggestion | None:
    """A checked suggestion, or None when the outline cannot be a room on this plan."""
    outline = _outline(room.get("outline"))
    if outline is None:
        return None
    label = " ".join(str(room.get("label") or "").split())[:NAME_MAX] or "Unlabelled room"
    kind = room.get("kind")
    hint = kind if kind in (*KINDS, "meeting_room") else "unknown"
    area = room.get("area_m2")
    try:
        area_m2 = Decimal(str(area)).quantize(Decimal("0.01")) if area is not None else None
    except ArithmeticError:
        area_m2 = None
    if area_m2 is not None and not (0 < area_m2 <= AREA_MAX):
        area_m2 = None
    desks = room.get("desks")
    if isinstance(desks, bool) or not isinstance(desks, int) or not 1 <= desks <= MAX_DESKS:
        desks = None
    # Desks drawn on the plan first; otherwise the area rule, worked out here, not by the AI.
    seats, source = desks, "desks" if desks else None
    if seats is None:
        seats = service.seats_for_area(area_m2, m2_per_seat)
        source = "area" if seats else None
    return RoomSuggestion(
        label=label,
        kind=KINDS.get(hint),
        kind_hint=hint,
        area_m2=area_m2,
        desks=desks,
        seats=seats,
        seats_source=source,
        outline=outline,
        existing_room_id=names.get(label.lower()),
    )


def _outline(points: Any) -> list[list[float]] | None:
    if not isinstance(points, list) or not (
        OUTLINE_MIN_POINTS <= len(points) <= OUTLINE_MAX_POINTS
    ):
        return None
    outline = []
    for point in points:
        if not (
            isinstance(point, list)
            and len(point) == 2
            and all(isinstance(n, int | float) and not isinstance(n, bool) for n in point)
        ):
            return None
        if any(n < -EDGE_SLACK or n > 1 + EDGE_SLACK for n in point):
            return None
        outline.append([round(min(1.0, max(0.0, float(n))), 4) for n in point])
    # Shoelace formula: the share of the plan the polygon covers.
    share = (
        abs(
            sum(
                x1 * y2 - x2 * y1
                for (x1, y1), (x2, y2) in zip(outline, outline[1:] + outline[:1], strict=True)
            )
        )
        / 2
    )
    return outline if share >= MIN_ROOM_SHARE else None


def _room_names(session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID) -> dict:
    """The floor's rooms by lower-case name, so a suggestion can match a room staff added."""
    rows = session.execute(
        select(func.lower(Room.name), Room.id).where(
            Room.tenant_id == tenant_id, Room.floor_id == floor_id
        )
    ).all()
    return dict(rows)


def _error_type(exc: anthropic.APIError) -> str:
    if isinstance(exc, anthropic.APITimeoutError):
        return "timeout"
    if isinstance(exc, anthropic.APIConnectionError):
        return "connection"
    if isinstance(exc, anthropic.RateLimitError):
        return "rate_limited"
    if isinstance(exc, anthropic.APIStatusError):
        return f"status_{exc.status_code}"
    return "api_error"
