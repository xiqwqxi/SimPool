"""Check the official signed asset envelope."""

import base64
from unittest import TestCase

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from arkrogue.materials.formats.signed_assets import verify_signature


def signing_key():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    numbers = private_key.public_key().public_numbers()

    def encode(number):
        return base64.b64encode(
            number.to_bytes((number.bit_length() + 7) // 8, "big")
        ).decode()

    public_key = (
        f"<RSAKeyValue><Modulus>{encode(numbers.n)}</Modulus>"
        f"<Exponent>{encode(numbers.e)}</Exponent></RSAKeyValue>"
    )
    return private_key, public_key


def sign(private_key, payload):
    return private_key.sign(payload, padding.PKCS1v15(), hashes.MD5()) + payload


class SignedAssetsTests(TestCase):
    def test_verifies_original_payload_bytes(self):
        private_key, public_key = signing_key()
        signed = sign(private_key, b"original bytes")
        verify_signature(signed, public_key)
        with self.assertRaises(InvalidSignature):
            verify_signature(signed + b"changed", public_key)

    def test_rejects_incomplete_signed_asset_or_public_key(self):
        _, public_key = signing_key()
        with self.assertRaisesRegex(ValueError, "signed payload"):
            verify_signature(b"x" * 128, public_key)
        with self.assertRaisesRegex(ValueError, "Modulus or Exponent"):
            verify_signature(b"x" * 129, "<RSAKeyValue />")
