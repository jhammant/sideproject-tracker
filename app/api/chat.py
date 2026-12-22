"""Chat: ask about the portfolio in plain English. Answers come from a chain of model providers and are grounded
in the site's own data by read-only look-ups; conversations are kept server-side so a reload finds them again.

Model tools are read-only. The tracker stores conversations and accounts for provider calls separately.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..logic import chat, chat_store
from .common import Conn

router = APIRouter(prefix="/api/chat")

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Turn = Annotated[str, StringConstraints(min_length=1, max_length=12_000)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatTurn(Body):
    role: Literal["user", "assistant"]
    content: Turn


class ChatAsk(Body):
    """Either `message` (the next question of a conversation kept here; leave `conversation_id` out to start one)
    or `messages` (a whole transcript ending with the question, answered once and not kept)."""
    message: Question | None = None
    conversation_id: int | None = None
    messages: Annotated[list[ChatTurn], Field(min_length=1, max_length=40)] | None = None

    @model_validator(mode="after")
    def one_form(self):
        if (self.message is None) == (self.messages is None):
            raise ValueError("send either message (with an optional conversation_id) or messages, not both")
        if self.messages is not None:
            if self.conversation_id is not None:
                raise ValueError("conversation_id goes with message, not with messages")
            if self.messages[-1].role != "user":
                raise ValueError("the last of messages must be the question (role user)")
        return self


def conversation_or_404(conn, conversation_id: int) -> dict:
    found = chat_store.conversation(conn, conversation_id)
    if not found:
        raise HTTPException(404, f"no conversation with the id {conversation_id}")
    return found


@router.get("/status")
def status(conn=Conn):
    """Which providers are configured (name, model and host: never a key), whether the chat can be used, exactly
    which setting is missing when it cannot, and which provider answered last."""
    chat_store.ensure(conn)
    state = chat.status()
    budget = chat.provider_budget(conn)
    if state["configured"] and not budget["allowed"]:
        state.update(configured=False, missing=budget["why"], fix="Check the chat budget and operator settings.")
    return {**state, "budget": budget, "last": chat_store.last_answer(conn)}


@router.post("")
def ask(body: ChatAsk, request: Request, conn=Conn):
    """One question in, one reply out, with the look-ups it made and the provider that answered. No conversation is
    kept when no provider answers (503 when none is configured, 502 when all of them failed)."""
    chat_store.ensure(conn)
    if body.messages is not None:
        history = [m.model_dump() for m in body.messages]
        question = None
    else:
        question = body.message
        earlier = chat_store.messages(conn, conversation_or_404(conn, body.conversation_id)["id"]) \
            if body.conversation_id is not None else []
        history = [{"role": m["role"], "content": m["content"]} for m in earlier] + [{"role": "user", "content": question}]
    try:
        reply = chat.answer(request.app.state.db_path, history)
    except chat.NotConfigured as error:
        raise HTTPException(503, f"The chat is not set up: {error.detail}") from None
    except chat.AllFailed as error:
        raise HTTPException(502, error.detail) from None
    except ValueError as error:                 # a transcript whose last turn is blank
        raise HTTPException(422, str(error)) from None
    out = reply.public()
    if question is None:
        return {"conversation_id": None, "user_message": None,
                "message": {"id": None, "conversation_id": None, "role": "assistant", "created_at": None, **out}, **out}
    conversation_id = body.conversation_id if body.conversation_id is not None else chat_store.create(conn, question)
    asked = chat_store.add(conn, conversation_id, "user", question)
    detail = {k: out[k] for k in chat_store.DETAIL_KEYS}
    said = chat_store.add(conn, conversation_id, "assistant", reply.content, reply.provider, reply.model, detail)
    return {"conversation_id": conversation_id, "conversation": chat_store.conversation(conn, conversation_id),
            "user_message": asked, "message": said, **out}


@router.get("/conversations")
def conversations(limit: int = Query(100, ge=1, le=500), conn=Conn):
    chat_store.ensure(conn)
    return {"conversations": chat_store.listing(conn, limit)}


@router.get("/conversations/{conversation_id}")
def read_conversation(conversation_id: int, conn=Conn):
    chat_store.ensure(conn)
    return {"conversation": conversation_or_404(conn, conversation_id),
            "messages": chat_store.messages(conn, conversation_id)}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, conn=Conn):
    chat_store.ensure(conn)
    conversation_or_404(conn, conversation_id)
    chat_store.delete(conn, conversation_id)
    return {"deleted": conversation_id}
