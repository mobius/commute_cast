import pytest

from app.llm import extract_json


def test_extract_json_from_markdown_fence():
    value = extract_json('```json\n{"recommendations": []}\n```')
    assert value == {"recommendations": []}


def test_extract_json_from_surrounding_text():
    value = extract_json('结果如下： {"recommendations":[{"episode_id":2}]} 谢谢')
    assert value["recommendations"][0]["episode_id"] == 2


def test_extract_json_rejects_non_object():
    with pytest.raises(ValueError):
        extract_json("[]")

