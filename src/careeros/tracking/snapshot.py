"""Encrypted local snapshots (M9, amendment A2).

A snapshot is one file holding a verified online backup of the database plus the blob
store (documents, writing samples), packed as a tar archive and encrypted with
AES-256-GCM under a key derived from your passphrase (scrypt, n=2**15, r=8, p=1, random
16-byte salt, random 12-byte nonce). Without the passphrase the file is useless; a wrong
passphrase or any modified byte fails authentication - nothing is restored.

Snapshots may never be written inside a git working tree (they contain personal data) and
are never committed or uploaded by CareerOS. Where you keep them (an external drive, your
own cloud folder) is your decision - see ``docs/CONNECTING.md``.

File layout: ``b"CAREEROS-SNAP1\\n" | salt(16) | nonce(12) | ciphertext+tag``.
"""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from careeros.core.backup import backup_database, restore_database, verify_backup
from careeros.core.db import DB_FILENAME
from careeros.core.errors import CareerOSError
from careeros.storage.location import find_git_root

MAGIC = b"CAREEROS-SNAP1\n"
MIN_PASSPHRASE = 12


class SnapshotError(CareerOSError):
    pass


def _key(passphrase: str, salt: bytes) -> bytes:
    if len(passphrase) < MIN_PASSPHRASE:
        raise SnapshotError(f"passphrase must be at least {MIN_PASSPHRASE} characters")
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode("utf-8"))


def _refuse_git(path: Path) -> None:
    root = find_git_root(path.parent if not path.exists() else path)
    if root is not None:
        raise SnapshotError(f"Refusing {path}: it is inside the git repository at {root}.")


@dataclass(frozen=True)
class SnapshotInfo:
    path: Path
    size: int
    files: int


def create_snapshot(data_dir: Path, dest: Path, passphrase: str) -> SnapshotInfo:
    dest = dest.expanduser().resolve()
    _refuse_git(dest)
    if dest.exists():
        raise SnapshotError(f"{dest} already exists; choose a new file name")
    key = _key(passphrase, salt := os.urandom(16))
    buf = io.BytesIO()
    files = 0
    with tempfile.TemporaryDirectory() as tmp:
        db_copy = Path(tmp) / DB_FILENAME
        backup_database(data_dir / DB_FILENAME, db_copy)
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(db_copy, arcname=DB_FILENAME)
            files += 1
            blobs = data_dir / "blobs"
            if blobs.is_dir():
                for p in sorted(blobs.rglob("*")):
                    if p.is_file() and not p.name.endswith(".tmp"):
                        tar.add(p, arcname=str(p.relative_to(data_dir)))
                        files += 1
    nonce = os.urandom(12)
    blob = MAGIC + salt + nonce + AESGCM(key).encrypt(nonce, buf.getvalue(), MAGIC)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_name(dest.name + ".tmp")
    tmp_dest.write_bytes(blob)
    tmp_dest.replace(dest)
    return SnapshotInfo(dest, len(blob), files)


def _open(path: Path, passphrase: str) -> tarfile.TarFile:
    raw = path.read_bytes()
    if not raw.startswith(MAGIC) or len(raw) < len(MAGIC) + 28:
        raise SnapshotError(f"{path} is not a CareerOS snapshot")
    salt = raw[len(MAGIC) : len(MAGIC) + 16]
    nonce = raw[len(MAGIC) + 16 : len(MAGIC) + 28]
    try:
        plain = AESGCM(_key(passphrase, salt)).decrypt(nonce, raw[len(MAGIC) + 28 :], MAGIC)
    except InvalidTag as exc:
        raise SnapshotError("wrong passphrase, or the snapshot was modified") from exc
    return tarfile.open(fileobj=io.BytesIO(plain), mode="r")


def restore_snapshot(
    path: Path, data_dir: Path, passphrase: str, *, expected_dataset_kind: str, force: bool = False
) -> list[str]:
    """Decrypt, verify the contained database, then restore it (the current database is
    saved first by ``restore_database``) and add any missing blobs. Returns notes."""
    notes: list[str] = []
    with _open(path.expanduser(), passphrase) as tar, tempfile.TemporaryDirectory() as tmp:
        members = tar.getmembers()
        for m in members:
            if not m.isfile() or m.name.startswith(("/", "..")) or ".." in Path(m.name).parts:
                raise SnapshotError(f"unsafe entry in snapshot: {m.name}")
        tar.extractall(tmp, filter="data")
        db_copy = Path(tmp) / DB_FILENAME
        check = verify_backup(db_copy)
        if not check.ok:
            raise SnapshotError("snapshot database failed verification: " + check.summary())
        data_dir.mkdir(parents=True, exist_ok=True)
        restored, saved = restore_database(
            db_copy, data_dir / DB_FILENAME, expected_dataset_kind=expected_dataset_kind,
            force=force,
        )  # fmt: skip
        if saved is not None:
            notes.append(f"previous database saved to {saved}")
        added = 0
        for m in members:
            if m.name == DB_FILENAME:
                continue
            target = data_dir / m.name
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((Path(tmp) / m.name).read_bytes())
                added += 1
        notes.append(f"restored {restored.summary()}; {added} document file(s) added")
    return notes
