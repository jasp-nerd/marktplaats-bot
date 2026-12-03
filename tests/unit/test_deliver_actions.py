"""Signed button data: fits Telegram's 64 bytes and cannot be forged by a group member."""

from __future__ import annotations

import pytest

from marktplaats_monitor.deliver import actions

KEY = actions.callback_key("123456:test-token")


def test_a_button_round_trips() -> None:
    data = actions.encode(KEY, actions.AI, "nl", "m2472737334", 12)
    assert actions.decode(KEY, data) == actions.Action("a", ("nl", "m2472737334", "12"))


def test_the_longest_real_button_fits() -> None:
    data = actions.encode(KEY, actions.AI, "be", "m9999999999", 2_147_483_647)
    assert len(data.encode()) <= actions.MAX_CALLBACK_BYTES


def test_a_forged_or_outdated_button_does_nothing() -> None:
    data = actions.encode(KEY, actions.BLOCK, "nl", 27087285)
    forged = data.replace("27087285", "11111111")
    other_bot = actions.callback_key("654321:other")
    assert actions.decode(KEY, forged) is None
    assert actions.decode(other_bot, data) is None
    assert actions.decode(KEY, actions.DONE) is None


def test_unknown_verbs_are_never_signed() -> None:
    with pytest.raises(ValueError, match="cannot encode"):
        actions.encode(KEY, "z", "1")


def test_fields_cannot_smuggle_a_separator() -> None:
    with pytest.raises(ValueError, match="cannot encode"):
        actions.encode(KEY, actions.HIDE, "nl", "m1:b")


def test_data_over_64_bytes_is_refused() -> None:
    with pytest.raises(ValueError, match="64 bytes"):
        actions.encode(KEY, actions.HIDE, "nl", "m" + "9" * 60)
