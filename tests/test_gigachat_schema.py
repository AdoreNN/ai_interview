import pytest
from pydantic import ValidationError

from app.agents.schemas.turn import StageTurnResponse
from grillo_contracts.gigachat_schema import gigachat_tool, validate_tool_result


def test_provider_tool_uses_string_ids_and_restores_omitted_empty_fields():
    tool = gigachat_tool(StageTurnResponse)
    source_ids = tool["function"]["parameters"]["properties"]["next_question"]["properties"]["source_ids"]
    assert source_ids["items"] == {"type": "string"}
    response = validate_tool_result(StageTurnResponse, {
        "decision": "new_topic", "next_question": {"topic": "SQL", "prompt": "Что такое индекс?"},
    })
    assert response.evaluation is None and response.reaction is None
    assert response.next_question.source_ids == []
    with pytest.raises(ValidationError):
        validate_tool_result(StageTurnResponse, {
            "decision": "new_topic", "next_question": {"topic": "SQL", "prompt": "Вопрос", "source_ids": ["not-uuid"]},
        })
