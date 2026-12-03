"""Turning the "where do alerts go" answers into a place's stored config.

The e-mail tests hand the result to Apprise itself, so a link Apprise would read
differently from what the form meant fails here rather than in someone's inbox.
"""

from __future__ import annotations

from typing import Any

import apprise
import pytest

from marktplaats_monitor.validation import InvalidInputError
from marktplaats_monitor.web.destinations import (
    apprise_urls,
    build,
    discord_url,
    email_url,
    new_ntfy_topic,
    ntfy_config,
)


def _parsed(url: str) -> Any:
    service = apprise.Apprise.instantiate(url)
    assert service is not None, f"Apprise could not read {url}"
    return service


def _custom(**fields: str) -> dict[str, str]:
    return {
        "email_address": "me@example.org",
        "email_provider": "custom",
        "email_smtp": "mail.example.org",
        **fields,
    }


def test_a_known_provider_signs_in_with_the_app_password() -> None:
    url = email_url(
        {"email_address": "me@gmail.com", "email_provider": "gmail", "email_password": "abcd efgh"}
    )

    assert _parsed(url).password == "abcd efgh"


def test_a_known_provider_needs_an_app_password() -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url({"email_address": "me@gmail.com", "email_provider": "gmail"})

    assert raised.value.field == "email_password"


def test_an_unknown_provider_is_refused() -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url({"email_address": "a@b.org", "email_provider": "aol", "email_password": "x"})

    assert raised.value.field == "email_provider"


def test_a_custom_server_is_where_the_mail_goes() -> None:
    service = _parsed(email_url(_custom(email_port="2525", email_security="none")))

    assert (service.smtp_host, service.port) == ("mail.example.org", 2525)


def test_a_custom_server_without_encryption_says_so() -> None:
    service = _parsed(email_url(_custom(email_security="none")))

    assert service.secure_mode == "insecure"


def test_a_custom_server_defaults_to_starttls_on_587() -> None:
    service = _parsed(email_url(_custom()))

    assert (service.secure_mode, service.port) == ("starttls", 587)


def test_ssl_picks_its_own_usual_port() -> None:
    service = _parsed(email_url(_custom(email_security="ssl")))

    assert service.port == 465


def test_a_custom_server_without_a_password_does_not_sign_in() -> None:
    service = _parsed(email_url(_custom(email_security="none")))

    assert not service.password


def test_a_custom_server_signs_in_as_the_address_by_default() -> None:
    service = _parsed(email_url(_custom(email_password="pw")))

    assert service.user == "me@example.org"


def test_a_custom_user_name_is_used_to_sign_in() -> None:
    service = _parsed(email_url(_custom(email_user="relay", email_password="p@ss/word")))

    assert (service.user, service.password) == ("relay", "p@ss/word")


def test_mail_from_a_custom_server_comes_from_the_address() -> None:
    service = _parsed(email_url(_custom(email_security="none")))

    assert service.from_addr[1] == "me@example.org"


def test_a_custom_server_needs_its_address() -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url(_custom(email_smtp=""))

    assert raised.value.field == "email_smtp"


@pytest.mark.parametrize("server", ["https://mail.example.org", "mail.example.org:587", "a b"])
def test_a_custom_server_is_only_a_name(server: str) -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url(_custom(email_smtp=server))

    assert raised.value.field == "email_smtp"


@pytest.mark.parametrize("port", ["0", "70000", "smtp"])
def test_a_port_out_of_range_is_refused(port: str) -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url(_custom(email_port=port))

    assert raised.value.field == "email_port"


def test_an_unknown_encryption_is_refused() -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url(_custom(email_security="tls13"))

    assert raised.value.field == "email_security"


def test_a_user_name_without_a_password_is_refused() -> None:
    with pytest.raises(InvalidInputError) as raised:
        email_url(_custom(email_user="relay"))

    assert raised.value.field == "email_password"


# --- The other kinds ---------------------------------------------------------------------


def test_a_webhook_link_without_https_is_completed() -> None:
    url = discord_url("discord.com/api/webhooks/123/abc-DEF")

    assert url == "https://discord.com/api/webhooks/123/abc-DEF"


def test_a_channel_link_says_where_the_webhook_link_is() -> None:
    with pytest.raises(InvalidInputError) as raised:
        discord_url("https://discord.com/channels/1/2")

    assert "Copy Webhook URL" in raised.value.message


def test_a_discord_error_comes_in_the_readers_language() -> None:
    with pytest.raises(InvalidInputError) as raised:
        discord_url("", "nl")

    assert raised.value.message == "Plak de webhook-link uit Discord."


def test_a_topic_on_another_ntfy_server_is_kept_whole() -> None:
    assert ntfy_config("https://ntfy.example.org/alerts/") == {
        "url": "https://ntfy.example.org/alerts"
    }


def test_a_topic_with_spaces_is_refused() -> None:
    with pytest.raises(InvalidInputError) as raised:
        ntfy_config("my alerts")

    assert raised.value.field == "ntfy_topic"


def test_a_new_ntfy_topic_is_this_apps_own() -> None:
    assert new_ntfy_topic().startswith("mm-")


def test_an_apprise_address_needs_its_service() -> None:
    with pytest.raises(InvalidInputError) as raised:
        apprise_urls("me@example.org")

    assert raised.value.field == "apprise_url"


def test_an_email_address_becomes_an_apprise_place() -> None:
    form = {"email_address": "me@gmail.com", "email_provider": "gmail", "email_password": "pw"}

    name, config = build("apprise", form)

    assert (name, config["urls"][0].startswith("mailtos://me:pw@gmail.com")) == (
        "E-mail and more",
        True,
    )


def test_a_typed_name_is_kept() -> None:
    form = {"name": "Mijn telefoon", "ntfy_topic": "mm-abc"}

    assert build("ntfy", form) == ("Mijn telefoon", {"topic": "mm-abc"})


def test_telegram_is_not_built_from_a_form() -> None:
    with pytest.raises(InvalidInputError) as raised:
        build("telegram", {})

    assert raised.value.field == "kind"
