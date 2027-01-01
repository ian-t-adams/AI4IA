"""Private, never-replayable composer claims in the conversation partition."""
from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .deletion_models import DeletionIntegrityError
from .models import Message, MessageRole, MessageStatus

Candidate = Literal["A", "B"]
MessageId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class ComposerConflict(Exception):
    def __init__(self, code: str = "conversation_changed") -> None:
        self.code = code
        super().__init__(code)


class ComposerIntent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^__ai4ia_composer_v1_[a-f0-9]{32}$")
    kind: Literal["composer_intent_v1"] = "composer_intent_v1"
    userId: str
    sessionId: str
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    promptId: MessageId
    status: Literal["pending", "complete", "unknown"] = "pending"
    resultIds: tuple[MessageId, ...] = Field(default=(), max_length=2)

    @classmethod
    def create(cls, intent_id: UUID, prompt: Message, request: BaseModel) -> ComposerIntent:
        # Only a digest and pointers survive /clear, never a second copy of the prompt.
        return cls(
            id=f"__ai4ia_composer_v1_{intent_id.hex}",
            userId=prompt.userId, sessionId=prompt.sessionId, promptId=prompt.id,
            fingerprint=sha256(request.model_dump_json().encode()).hexdigest(),
        )

    def check_messages(self, prompt: Message, results: list[Message]) -> None:
        if (
            self.status != "pending" or self.resultIds or prompt.id != self.promptId
            or prompt.role != MessageRole.user
            or any(m.userId != self.userId or m.sessionId != self.sessionId for m in [prompt, *results])
            or any(m.role != MessageRole.assistant for m in results)
            or len(results) not in (0, 2 if prompt.comparison else 1)
        ):
            raise DeletionIntegrityError("Composer message identity mismatch")

    def finished(self, results: list[Message]) -> ComposerIntent:
        return self.model_copy(update={
            "status": "complete" if results else "unknown",
            "resultIds": tuple(m.id for m in results),
        })

    @classmethod
    def persisted(cls, raw: dict[str, Any], owner: str, session_id: str) -> ComposerIntent:
        try:
            value = cls.model_validate({k: v for k, v in raw.items() if not k.startswith("_")})
        except ValidationError as exc:
            raise DeletionIntegrityError("Unexpected composer control") from exc
        if (
            value.userId != owner or value.sessionId != session_id
            or value.model_dump(mode="json") != {k: v for k, v in raw.items() if not k.startswith("_")}
            or (value.status == "complete") != bool(value.resultIds)
            or len(set((value.promptId, *value.resultIds))) != len(value.resultIds) + 1
        ):
            raise DeletionIntegrityError("Invalid composer control")
        return value


def selected_exchange(
    messages: list[Message], comparison_id: str, candidate: Candidate,
) -> list[Message]:
    exchange = messages[-3:]
    if len(exchange) != 3:
        raise ComposerConflict()
    for message, label in zip(exchange, (None, "A", "B"), strict=True):
        group = message.comparison
        if (
            group is None or group.id != comparison_id or group.candidate != label
            or message.role != (MessageRole.user if label is None else MessageRole.assistant)
        ):
            raise ComposerConflict()
    for message in exchange[1:]:
        group = message.comparison
        if group and group.selected and group.candidate != candidate:
            raise ComposerConflict("already_selected")
    index = 1 if candidate == "A" else 2
    chosen = exchange[index].model_copy(deep=True)
    if not chosen.comparison or chosen.status != MessageStatus.complete or not chosen.content.strip():
        raise ComposerConflict("candidate_unavailable")
    exchange[0] = exchange[0].model_copy(update={"fromCommand": False})
    chosen.fromCommand = False
    chosen.comparison.selected = True
    exchange[index] = chosen
    return exchange
