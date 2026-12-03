from ten_ai_base.struct import LLMRequest, MLLMClientRegisterTool
from ten_ai_base.types import LLMToolMetadata


GESTURE = {
    "name": "perform_gesture",
    "description": "Gesture",
    "parameters": [],
    "silent_result": True,
}


def test_a_tool_without_the_flag_is_not_silent() -> None:
    legacy = {k: v for k, v in GESTURE.items() if k != "silent_result"}

    assert LLMToolMetadata.model_validate(legacy).silent_result is False


def test_the_flag_survives_tool_registration_hops() -> None:
    tool = LLMToolMetadata.model_validate(GESTURE)

    registered = MLLMClientRegisterTool.model_validate_json(
        MLLMClientRegisterTool(tool=tool).model_dump_json()
    )
    requested = LLMRequest.model_validate_json(
        LLMRequest(request_id="r1", messages=[], tools=[tool]).model_dump_json()
    )

    assert registered.tool.silent_result is True
    assert requested.tools is not None
    assert requested.tools[0].silent_result is True
