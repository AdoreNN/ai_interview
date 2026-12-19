from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.job import Job
from app.models.user import User
from app.services.analyst import request_analyst_reply
from app.services.interviews_v2 import mutate_interview, replay_mutation
from app.services.reports import ready_report_job
from app.services.sessions import get_interview_session
from grillo_contracts.analyst import (
    AnalystChatRequest,
    ChatAsk,
    ChatHistoryEntry,
    ChatReply,
    History,
)


def report_history(job: Job) -> History:
    return History(messages=(job.result or {}).get("chat", []))


def ask_analyst(db: Session, user: User, session_id: UUID, key: str, payload: ChatAsk) -> ChatReply:
    session = get_interview_session(db, user, session_id, api_version=2)
    replay = replay_mutation(db, session, "ask_analyst", key, ChatReply, payload)
    if replay is not None:
        return replay

    job = ready_report_job(db, session)
    job_id = job.id
    previous = report_history(job)
    snapshot = job.payload.get("report") or job.payload["interview"]
    request = AnalystChatRequest.model_validate({
        "report": (job.result or {})["report"], "turns": snapshot["turns"],
        "history": [entry.model_dump(include={"role", "content"}) for entry in previous.messages[-40:]],
        "question": payload.question,
    })
    db.rollback()
    answer = request_analyst_reply(request)

    session = get_interview_session(db, user, session_id, api_version=2, lock=True)

    def publish() -> ChatReply:
        current = ready_report_job(db, session)
        history = report_history(current)
        # A concurrent question may have changed the context used by the analyst.
        if current.id != job_id or len(history.messages) != len(previous.messages):
            raise HTTPException(409, "The report chat changed while the reply was being prepared")
        reply = ChatReply(message_id=uuid4(), answer=answer.answer, evidence=answer.evidence)
        history.messages.extend((
            ChatHistoryEntry(message_id=uuid4(), role="user", content=payload.question, evidence=[]),
            ChatHistoryEntry(
                message_id=reply.message_id, role="assistant", content=reply.answer, evidence=reply.evidence,
            ),
        ))
        current.result = {**(current.result or {}), "chat": history.model_dump(mode="json")["messages"]}
        return reply

    return mutate_interview(db, session, "ask_analyst", key, ChatReply, publish, payload)
