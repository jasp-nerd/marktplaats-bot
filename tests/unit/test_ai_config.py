"""The presets the setup wizard offers, and the config they produce."""

from __future__ import annotations

import pytest

from marktplaats_monitor.ai.config import PRESETS, preset


def test_preset_ids_are_unique() -> None:
    ids = [candidate.id for candidate in PRESETS]
    assert len(ids) == len(set(ids))


def test_openrouter_is_first_with_haiku() -> None:
    assert (PRESETS[0].id, PRESETS[0].default_model) == ("openrouter", "anthropic/claude-haiku-5.5")


def test_preset_config_keeps_the_key_out_of_its_repr() -> None:
    cfg = preset("openrouter").config(api_key="sk-or-secret")
    assert "sk-or-secret" not in repr(cfg)


def test_ollama_photos_are_inlined_because_it_cannot_fetch_urls() -> None:
    assert preset("ollama").config().image_mode == "base64"


def test_openai_preset_turns_reasoning_down() -> None:
    assert preset("openai").config().extra_body == {"reasoning_effort": "minimal"}


def test_chosen_model_wins_over_the_default() -> None:
    assert preset("ollama").config(model="gemma4").model == "gemma4"


def test_unknown_preset_is_a_key_error() -> None:
    with pytest.raises(KeyError):
        preset("nope")
