"""Twelve-word recovery keys.

A recovery key is a second, independent way to unlock the private key bundle
when the password is gone. It never replaces the password: the bundle is
sealed twice, once under each. Both are Argon2id -> XChaCha, so the phrase
gains the same slow-hash protection as a password.

The phrase is only 96 bits of entropy, which is why it is treated as a
secret: it is never sent anywhere, never logged, and only ever stored
sealed.
"""

import json
import secrets
import time

from . import sodium_wrapper as sw

WORDS = (
    "acorn amber anchor apple apron arrow atlas autumn badge bamboo banner "
    "barley basket beacon berry birch bishop blanket blossom bolt bottle "
    "boulder branch brass breeze brick bridge brook bucket butter cabin "
    "cactus candle canyon carbon cargo carpet castle cedar chalk cherry "
    "chisel cider circle cliff cloud clover coast cobalt comet copper coral "
    "cradle crane crater crimson crystal cypress daisy dawn delta desert "
    "diamond dock dolphin dome drift dune eagle earth ember falcon feather "
    "fern ferry field finch flame flint fog forest fossil fountain fox frost "
    "galaxy garden garnet geyser ginger glacier glade glass globe granite "
    "grape grove hail harbor hawk hazel heather hedge heron hill hollow "
    "honey horizon iceberg iris island ivory ivy jade jasper jungle juniper "
    "kelp kettle key kite lagoon lake lantern larch laurel lava leaf ledge "
    "lemon lily linen lion lizard lobe lotus lunar lynx maple marble marsh "
    "meadow mesa meteor mint mirror mist mole moon moss moth nectar needle "
    "night north oak oasis ocean olive onyx opal orbit orchid otter owl "
    "palm panda paper peach pearl pebble pepper petal pine pint plume pond "
    "poppy prairie prism pulse quartz quill rain raven reef ridge river "
    "robin rocket root rose ruby rust saddle sage salmon sand sapphire "
    "scarf shale shell shore sierra silver sky slate snow solar sparrow "
    "spruce star steel stone storm summit sun swan sweet thorn thunder "
    "tide timber topaz torch trail tulip tundra twig umber valley vapor "
    "velvet violet vista walnut wave wheat willow wind winter wren yarrow "
    "yew zenith zephyr zinc"
).split()

WORDS_PER_KEY = 12
PERMANENT_WORDS = 14


def new_phrase(count: int = WORDS_PER_KEY) -> str:
    return " ".join(secrets.choice(WORDS) for _ in range(count))


def new_short_phrase() -> str:
    """The permanent fourteen-word key (never changeable)."""
    return new_phrase(PERMANENT_WORDS)


def looks_like_short(phrase: str) -> bool:
    words = normalise(phrase).split()
    return len(words) == PERMANENT_WORDS and all(w in WORDS for w in words)


def normalise(phrase: str) -> str:
    return " ".join((phrase or "").lower().split())


def looks_valid(phrase: str) -> bool:
    words = normalise(phrase).split()
    return len(words) == WORDS_PER_KEY and all(w in WORDS for w in words)


def _material(phrase: str, account: str) -> str:
    return f"{(account or '').strip().lower()}|{normalise(phrase)}"


def seal_bound(private_bundle: dict, phrase: str, account: str) -> dict:
    """Strong, account-bound seal for the permanent four-word key.

    Binding the account name into the KDF means the same four words do not
    produce the same key for another user, and an attacker cannot reuse a
    precomputed table across accounts."""
    key, salt = sw.derive_strong_key(_material(phrase, account))
    blob = sw.aead_encrypt(key, json.dumps(private_bundle).encode("utf-8"))
    return {
        "version": 1,
        "kdf": "argon2id-strong",
        "words": PERMANENT_WORDS,
        "account_bound": True,
        "salt": sw.b64(salt),
        "blob": sw.b64(blob),
        "created": time.time(),
    }


def open_bound(payload: dict, phrase: str, account: str) -> dict:
    salt = sw.unb64(payload["salt"])
    key, _ = sw.derive_strong_key(_material(phrase, account), salt=salt)
    try:
        plaintext = sw.aead_decrypt(key, sw.unb64(payload["blob"]))
    except Exception:
        raise ValueError("that recovery key does not match this account")
    return json.loads(plaintext)


def seal(private_bundle: dict, phrase: str) -> dict:
    key, salt = sw.derive_vault_key(normalise(phrase))
    blob = sw.aead_encrypt(key, json.dumps(private_bundle).encode("utf-8"))
    return {
        "version": 1,
        "kdf": "argon2id",
        "words": WORDS_PER_KEY,
        "salt": sw.b64(salt),
        "blob": sw.b64(blob),
        "created": time.time(),
    }


def open_sealed(payload: dict, phrase: str) -> dict:
    if not isinstance(payload, dict) or "salt" not in payload or "blob" not in payload:
        raise ValueError("this recovery file is damaged")
    salt = sw.unb64(payload["salt"])
    key, _ = sw.derive_vault_key(normalise(phrase), salt=salt)
    try:
        plaintext = sw.aead_decrypt(key, sw.unb64(payload["blob"]))
    except Exception:
        raise ValueError("that recovery key does not match this account")
    return json.loads(plaintext)
