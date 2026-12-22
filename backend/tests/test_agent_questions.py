"""The evaluation: 20 questions, the tool call each leads to, and the facts in the answer.

No model runs here. What is checked is that the expected call is one the tools
accept, and that its answer holds what an assistant needs to say, labels and
missing data included. Which call an assistant picks is tried by hand
(docs/agent-tools.md).
"""

import json
import re

import pytest

import main
from tests import agent_world


@pytest.mark.parametrize("q", agent_world.EVALUATION["questions"], ids=lambda q: q["question"])
async def test_question(q, monkeypatch):
    world = agent_world.install(monkeypatch)
    async with main.lifespan(main.app), world.client() as client:
        if "feeds_down_for_s" in q:
            await client.call_tool(q["tool"], q["arguments"])  # a first caller fills the counts
            world.feeds_down, world.ahead = True, q["feeds_down_for_s"]
        result = await client.call_tool(q["tool"], q["arguments"])
    assert result.is_error is q.get("is_error", False), result.content[0].text
    for path, expected in q["facts"].items():
        assert look_up(result.structured_content, path) == expected, path
    for words in q["says"]:
        assert words in result.content[0].text
    if not result.is_error:
        assert json.loads(result.content[0].text) == result.structured_content
    assert world.unexpected == []


def look_up(value, path: str):
    """'a.b', 'a[0].b', or 'a[*].b' for that field of every item."""
    head, every, rest = path.partition("[*].")
    for step in re.findall(r"[^.\[\]]+", head):
        value = value[int(step) if step.isdigit() else step]
    return [look_up(item, rest) for item in value] if every else value


def test_there_are_twenty_different_questions():
    questions = [q["question"] for q in agent_world.EVALUATION["questions"]]
    assert len(questions) == len(set(questions)) == 20
