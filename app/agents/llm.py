from functools import lru_cache

from langchain_core.messages import AIMessage, BaseMessage
from langchain_gigachat.chat_models import GigaChat

from app.core.config import get_llm_settings


STUB_QUESTIONS = {
    "HRTurn": (
        ("teamwork", "Расскажите о сложной командной ситуации и вашей личной роли."),
        ("motivation", "Что вас привлекло в этой роли?"),
        ("growth", "Какой навык вы развивали в последнее время?"),
    ),
    "TechTurn": (
        ("sql", "Как вы диагностируете медленный SQL-запрос в production?"),
        ("async", "Что происходит, когда корутина доходит до await?"),
        ("decorators", "Как вы написали бы декоратор для замера времени выполнения?"),
        ("algorithms", "Как найти дубликаты в большом списке и оценить сложность решения?"),
    ),
    "ManagerTurn": (
        ("planning", "Как вы оценивали сроки задачи при неполных требованиях?"),
        ("processes", "Как вы организуете разбор инцидента после восстановления сервиса?"),
        ("metrics", "Как вы проверите, что изменение процесса помогло команде?"),
    ),
}


class StubStructuredLLM:
    def __init__(self, schema: type):
        self.schema = schema

    def invoke(self, messages: list[BaseMessage]):
        payload = {
            "reason": "Локальная stub-оценка.",
            "evaluation": 7,
            "reaction": "",
        }
        name = self.schema.__name__
        if name == "StageEval":
            return self.schema(**payload)

        questions = STUB_QUESTIONS[name]
        history = [message.content for message in messages if isinstance(message, AIMessage)]
        topic, question = next(
            ((topic, question) for topic, question in questions
             if not any(isinstance(reply, str) and reply.endswith(question) for reply in history)),
            questions[0],
        )
        if not any(isinstance(reply, str) and reply.endswith(questions[0][1]) for reply in history):
            payload["reaction"] = "Здравствуйте." if not history else {
                "HRTurn": "Перейдём к вашему опыту работы.",
                "TechTurn": "Перейдём к технической части.",
                "ManagerTurn": "Теперь поговорим о работе команды.",
            }[name]
        payload.update(move_on=True, question=question, topic=topic)
        if name == "TechTurn":
            payload["difficulty"] = "middle"
        return self.schema(**payload)


class StubLLM:
    def with_structured_output(self, schema: type) -> StubStructuredLLM:
        return StubStructuredLLM(schema)


@lru_cache
def get_llm(temperature: float = 0.5) -> GigaChat | StubLLM:
    settings = get_llm_settings()
    if settings.llm_mode == "stub":
        return StubLLM()
    return GigaChat(
        credentials=settings.gigachat_credentials.get_secret_value(),
        scope=settings.gigachat_scope,
        verify_ssl_certs=settings.gigachat_verify_ssl,
        ca_bundle_file=settings.gigachat_ca_bundle_file or None,
        model=settings.gigachat_model,
        temperature=temperature,
        max_tokens=1024,
        timeout=20.0,
        max_retries=0,
    )
