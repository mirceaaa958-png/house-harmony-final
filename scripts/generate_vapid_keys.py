"""
Ruleaza o singura data pentru a genera cheile VAPID necesare notificarilor push.
Rezultatul se copiaza in fisierul .env:

    VAPID_PUBLIC_KEY=...
    VAPID_PRIVATE_KEY=...
    VAPID_SUBJECT=mailto:admin@example.com

Necesita: pip install py_vapid
"""
from py_vapid import Vapid02


def main():
    vapid = Vapid02()
    vapid.generate_keys()
    public_key = vapid.public_key_bytes_urlsafe_b64().decode("utf-8") if hasattr(vapid, "public_key_bytes_urlsafe_b64") else None

    # py_vapid API varies by version; fall back to raw key export helpers.
    from py_vapid.utils import b64urlencode
    from cryptography.hazmat.primitives import serialization

    public_bytes = vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    private_bytes = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")

    print("VAPID_PUBLIC_KEY=" + b64urlencode(public_bytes))
    print("VAPID_PRIVATE_KEY=" + b64urlencode(private_bytes))
    print("VAPID_SUBJECT=mailto:admin@example.com")


if __name__ == "__main__":
    main()
