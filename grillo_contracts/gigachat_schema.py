from typing import Any

from langchain_gigachat.chat_models import GigaChat
from langchain_gigachat.utils.function_calling import convert_to_gigachat_tool
from pydantic import BaseModel


def gigachat_tool(schema: type[BaseModel]) -> dict:
    tool = convert_to_gigachat_tool(schema)

    def remove_uuid_format(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("format") == "uuid":
                # The provider accepts string UUIDs, but rejects the JSON Schema UUID format.
                node.pop("format")
            for value in node.values():
                remove_uuid_format(value)
        elif isinstance(node, list):
            for value in node:
                remove_uuid_format(value)

    remove_uuid_format(tool)
    return tool


def structured_model(model: Any, schema: type[BaseModel]):
    return model.with_structured_output(gigachat_tool(schema) if isinstance(model, GigaChat) else schema)


def validate_tool_result(schema: type[BaseModel], value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    original = schema.model_json_schema()

    def restore_nulls(data: Any, definition: dict) -> Any:
        if "$ref" in definition:
            definition = original["$defs"][definition["$ref"].rsplit("/", 1)[-1]]
        choices = definition.get("anyOf", [])
        if choices and data is not None:
            non_null = [choice for choice in choices if choice.get("type") != "null"]
            if len(non_null) == 1:
                return restore_nulls(data, non_null[0])
        if isinstance(data, dict):
            data = dict(data)
            for key, field in definition.get("properties", {}).items():
                if key in data:
                    data[key] = restore_nulls(data[key], field)
                elif key in definition.get("required", []) and any(
                    choice.get("type") == "null" for choice in field.get("anyOf", [])
                ):
                    # GigaChat represents nullable tool arguments as optional properties.
                    data[key] = None
                elif key in definition.get("required", []) and field.get("type") == "array" and not field.get("minItems", 0):
                    # The service may omit empty lists, including source IDs for a general question.
                    data[key] = []
        elif isinstance(data, list) and "items" in definition:
            data = [restore_nulls(item, definition["items"]) for item in data]
        return data

    return schema.model_validate(restore_nulls(value, original))
