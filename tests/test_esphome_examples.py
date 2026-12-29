"""The relay firmware examples must really switch the relay off.

They are compiled in CI (.github/workflows/esphome.yaml); these checks catch the mistakes a
compiler accepts: acting on the select's previous option, and a light call never performed.
"""

import re
from pathlib import Path

import pytest

EXAMPLES = sorted(
    (Path(__file__).parent.parent / "esphome_component").glob("*.yaml")
)
EXAMPLES = [p for p in EXAMPLES if p.name != "secrets.yaml"]
IDS = [p.name for p in EXAMPLES]


def test_examples_found():
    assert len(EXAMPLES) == 7


@pytest.mark.parametrize("path", EXAMPLES, ids=IDS)
def test_every_light_call_is_performed(path):
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"\.turn_(?:on|off)\(\)\s*;(?!\s*(?:call\.|//))", text)
    # A call kept in a variable has to be performed as well.
    assert text.count("auto call =") == text.count("call.perform();")


@pytest.mark.parametrize("path", EXAMPLES, ids=IDS)
def test_set_action_uses_the_new_option(path):
    text = path.read_text(encoding="utf-8")
    for action in re.findall(r"set_action:\n(?:(?: {6,}.*|\s*)\n)+", text):
        assert 'x == "Off"' in action
        assert "current_option()" not in action
        assert not re.search(r"mode_select\w*\)\.state", action)
