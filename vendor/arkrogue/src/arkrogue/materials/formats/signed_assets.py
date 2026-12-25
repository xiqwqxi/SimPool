"""Verify official signed assets."""

import base64
import xml.etree.ElementTree as ET

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding, rsa


def verify_signature(data, key_xml):
    document = ET.fromstring(key_xml)
    modulus, exponent = document.findtext("Modulus"), document.findtext("Exponent")
    if modulus is None or exponent is None:
        raise ValueError("Original XML public key has no Modulus or Exponent")
    public_key = rsa.RSAPublicNumbers(
        int.from_bytes(base64.b64decode(exponent), "big"),
        int.from_bytes(base64.b64decode(modulus), "big"),
    ).public_key()
    if public_key.key_size != 1024 or len(data) <= 128:
        raise ValueError("Expected a 1024-bit original key and signed payload")
    public_key.verify(data[:128], data[128:], rsa_padding.PKCS1v15(), hashes.MD5())
