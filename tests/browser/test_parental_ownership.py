"""New UI child stays distinct from an outer-owned unrelated child."""

import json
import uuid

import pytest
from tests.browser.steps.parental_steps import (
    _create_child,
    open_parental_page,
    reload_parental_page,
    see_btestkid_card,
)
from tests.browser.support.lab_actions import _create_owned_child, _delete_owned_child, _python
from tests.browser.support.lab_router import protected_state, sweep_test_resources


@pytest.mark.browser
@pytest.mark.slow
def test_child_creation_preserves_unrelated_child(ezui):
    sentinel = uuid.uuid4().hex[:8]
    name = f"Unrelated {sentinel}"
    mac = "02:ed:" + ":".join(sentinel[i : i + 2] for i in range(0, 8, 2))
    ezui.cleanup.append(lambda: _delete_owned_child(sentinel, name))
    _create_owned_child(sentinel, name, mac)
    before = protected_state()
    open_parental_page(ezui)
    _create_child(ezui)
    assert ezui._child_id != sentinel
    reload_parental_page(ezui)
    see_btestkid_card(ezui)
    sweep_test_resources()
    sweep_test_resources()
    assert protected_state() == before
    ids = json.loads(
        _python(
            "from ezui.core import parental as p; import json; "
            "p.control.load(); "
            "print(json.dumps([kid.id for kid in p.control.children.values()]))"
        )
    )
    assert sentinel in ids
    assert ezui._child_id not in ids
