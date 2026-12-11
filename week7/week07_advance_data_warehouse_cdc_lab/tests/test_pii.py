"""Field encryption of customer data (app/pii.py)."""

import pytest
from cryptography.exceptions import InvalidTag

import pii


def test_round_trip():
    sealed = pii.encrypt("Sokha Chan", "customer_name")
    assert sealed.startswith(pii.PREFIX)
    assert "Sokha" not in sealed
    assert pii.decrypt(sealed, "customer_name") == "Sokha Chan"


def test_same_value_encrypts_differently():
    assert pii.encrypt("012345678", "phone") != pii.encrypt("012345678", "phone")


def test_value_cannot_move_to_another_field():
    sealed = pii.encrypt("012345678", "phone")
    with pytest.raises(InvalidTag):
        pii.decrypt(sealed, "customer_name")


def test_tampering_is_detected():
    sealed = pii.encrypt("012345678", "phone")
    tampered = sealed[:-2] + ("A" if sealed[-2] != "A" else "B") + sealed[-1]
    with pytest.raises(InvalidTag):
        pii.decrypt(tampered, "phone")


def test_plain_and_missing_values_pass_through():
    assert pii.decrypt("plain text", "phone") == "plain text"
    assert pii.decrypt(None, "phone") is None
    assert pii.encrypt(None, "phone") is None


def test_encrypting_twice_keeps_one_layer():
    sealed = pii.encrypt("Dara", "customer_name")
    assert pii.encrypt(sealed, "customer_name") == sealed


def test_phone_digest_is_stable_and_trimmed():
    assert pii.phone_digest("012345678") == pii.phone_digest(" 012345678 ")
    assert pii.phone_digest("012345678") != pii.phone_digest("012345679")
    assert len(pii.phone_digest("012345678")) == 64


def test_reveal_and_seal_touch_only_customer_fields():
    row = pii.seal({"customer_name": "Vanna", "phone": "011223344", "city": "Kep"})
    assert row["city"] == "Kep" and pii.is_encrypted(row["phone"])
    assert pii.reveal(row) == {"customer_name": "Vanna", "phone": "011223344", "city": "Kep"}
