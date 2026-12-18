"""Encryption of the files the public repository holds (config, listings, favourites).

AES-256-GCM, one random 12-byte nonce per file: b"BCNP1" + nonce + ciphertext-and-tag.
The Android app decrypts the same format with javax.crypto ("AES/GCM/NoPadding").

The 32-byte key, base64-encoded, comes from:
  - the BCN_CLE environment variable (GitHub Actions secret), or
  - the local file `.cle` next to config.yaml (never committed, see .gitignore).

Command line:
  python -m bcn_pisos.coffre nouvelle-cle            creates .cle (refuses to overwrite)
  python -m bcn_pisos.coffre chiffrer config.yaml    writes config.yaml.chiffre
  python -m bcn_pisos.coffre dechiffrer config.yaml.chiffre   writes config.yaml
"""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ENTETE = b"BCNP1"
FICHIER_CLE = Path(".cle")


class CleAbsente(RuntimeError):
    pass


def cle(dossier: Path | None = None) -> bytes:
    """The key, from BCN_CLE or the local .cle file."""
    brute = os.environ.get("BCN_CLE", "").strip()
    if not brute:
        f = (dossier or Path.cwd()) / FICHIER_CLE
        if f.exists():
            brute = f.read_text().strip()
    if not brute:
        raise CleAbsente("clé absente : définissez BCN_CLE ou créez .cle (python -m bcn_pisos.coffre nouvelle-cle)")
    k = base64.b64decode(brute)
    if len(k) != 32:
        raise CleAbsente("clé invalide : 32 octets attendus (base64)")
    return k


def chiffrer(donnees: bytes, k: bytes) -> bytes:
    nonce = os.urandom(12)
    return ENTETE + nonce + AESGCM(k).encrypt(nonce, donnees, ENTETE)


def dechiffrer(blob: bytes, k: bytes) -> bytes:
    if not blob.startswith(ENTETE):
        raise ValueError("format inconnu (en-tête BCNP1 absent)")
    nonce = blob[len(ENTETE):len(ENTETE) + 12]
    return AESGCM(k).decrypt(nonce, blob[len(ENTETE) + 12:], ENTETE)


def _main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, *rest = argv
    if cmd == "nouvelle-cle":
        if FICHIER_CLE.exists():
            print(".cle existe déjà : je ne l'écrase pas")
            return 1
        FICHIER_CLE.write_text(base64.b64encode(os.urandom(32)).decode() + "\n")
        FICHIER_CLE.chmod(0o600)
        print(".cle créée (à garder secrète, ne jamais la committer)")
        return 0
    if cmd in ("chiffrer", "dechiffrer") and len(rest) == 1:
        src = Path(rest[0])
        k = cle()
        if cmd == "chiffrer":
            dst = src.with_name(src.name + ".chiffre")
            dst.write_bytes(chiffrer(src.read_bytes(), k))
        else:
            dst = src.with_name(src.name.removesuffix(".chiffre"))
            dst.write_bytes(dechiffrer(src.read_bytes(), k))
        print(f"{src} → {dst}")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
