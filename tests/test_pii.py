# SPDX-License-Identifier: AGPL-3.0-or-later
# Alle Beispieltexte sind erfunden; Nummern und Adressen sind fiktiv.

import pytest

from gi_kalender.pii import (
    EMAIL_PLACEHOLDER,
    HANDLE_PLACEHOLDER,
    PHONE_PLACEHOLDER,
    scrub,
)


@pytest.mark.parametrize(
    "phone",
    [
        "0641 1234567",
        "0641/123456",
        "0641-12 34 56",
        "(0641) 123456",
        "+49 641 1234567",
        "+49 (0)641 123456",
        "0049 170 1234567",
        "0170-1234567",
        "+491701234567",
    ],
)
def test_phone_numbers_are_removed(phone):
    out = scrub(f"Anmeldung unter {phone} bis Freitag.")
    assert out == f"Anmeldung unter {PHONE_PLACEHOLDER} bis Freitag."


@pytest.mark.parametrize(
    "text",
    [
        "Am 05.12.2026 um 19:00 Uhr",
        "Treffen 09:00 - 12:00",
        "Ostanlage 25, 35390 Gießen",
        "Eintritt 5,00 € / ermäßigt 3,00 €",
        "Samstag, 1.12. ab 14 Uhr",
        "2026-12-05",
        "Raum 0.12",
        "Bus Linie 10",
    ],
)
def test_dates_times_and_addresses_survive(text):
    assert scrub(text) == text


def test_email_is_removed():
    out = scrub("Schreibt an kontakt.person+info@example.org oder kommt vorbei.")
    assert out == f"Schreibt an {EMAIL_PLACEHOLDER} oder kommt vorbei."


def test_private_handle_is_removed():
    assert scrub("Fragen an @max_muster") == f"Fragen an {HANDLE_PLACEHOLDER}"


def test_allowed_handle_survives_case_insensitive():
    out = scrub("Folgt @Beispiel_Gruppe und fragt @max_muster", allowed_handles=["beispiel_gruppe"])
    assert out == f"Folgt @Beispiel_Gruppe und fragt {HANDLE_PLACEHOLDER}"


def test_allowed_handle_with_at_prefix_in_allowlist():
    assert scrub("@kanal", allowed_handles=["@kanal"]) == "@kanal"


def test_tme_link_of_person_is_removed():
    out = scrub("Infos: https://t.me/max_muster", allowed_handles=["kanal"])
    assert out == f"Infos: https://t.me/{HANDLE_PLACEHOLDER}"


def test_tme_link_of_allowed_channel_survives():
    text = "Mehr auf https://t.me/kanal/123"
    assert scrub(text, allowed_handles=["kanal"]) == text


def test_tme_invite_link_survives():
    text = "Gruppe: https://t.me/joinchat/AbCdEf"
    assert scrub(text) == text


def test_email_domain_is_not_treated_as_handle():
    out = scrub("info@example.de")
    assert out == EMAIL_PLACEHOLDER
    assert HANDLE_PLACEHOLDER not in out


def test_mixed_post():
    text = (
        "Demo am Samstag, 05.12. um 14 Uhr am Kirchenplatz! "
        "Orga: @privat_person, Tel. 0641 9876543, Mail orga@example.org"
    )
    out = scrub(text)
    assert "05.12." in out and "14 Uhr" in out and "Kirchenplatz" in out
    assert "privat_person" not in out
    assert "9876543" not in out
    assert "orga@example.org" not in out


def test_scrub_is_idempotent():
    text = "Tel. 0641 1234567, @max_muster, a@b.de"
    once = scrub(text)
    assert scrub(once) == once
