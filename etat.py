"""État du programme (base, caches, journal) gardé CHIFFRÉ dans la branche `etat`.

Les données brutes des sources (prévisions, cours, titres de presse) ne sont donc jamais publiées en clair.
Usage sur ton ordinateur : python etat.py recuperer   -> copie lisible dans recuperation/
"""
from __future__ import annotations

import io
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
BRANCH = "etat"
BOT = {"NAME": "github-actions[bot]", "EMAIL": "41898282+github-actions[bot]@users.noreply.github.com"}
FILES = ("data/cache_flux.json", "data/cache_showmytrades.json", "data/lanceur.json", "data/limites.json",
         "data/notifications.json", "data/actions.json", "data/sec_tailles.json", "data/actualite.json", "data/alertes.json",
         "journal/veille.log", *(f"journal/veille.log.{i}" for i in range(1, 6)))

PUBLIC = ("systeme.json", "actualite.json")


def git(*args: str, data: bytes | None = None) -> bytes:
    env = {**os.environ, **{f"GIT_{who}_{k}": v for who in ("AUTHOR", "COMMITTER") for k, v in BOT.items()}}
    return subprocess.run(["git", *args], cwd=BASE, input=data, capture_output=True, check=True, env=env).stdout


def cipher() -> Fernet:
    load_dotenv(BASE / ".env", override=False)
    key = (os.getenv("ETAT_CLE") or "").strip()
    if not key:
        raise RuntimeError("ETAT_CLE absente")
    return Fernet(key.encode())


def pack(base: Path = BASE) -> bytes:
    """Consistent copy of the database (even in WAL mode) plus caches and log."""
    buffer = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        copy = Path(tmp) / "base.db"
        src, dst = sqlite3.connect(base / "data/veille_bourse.db"), sqlite3.connect(copy)
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        src.close()
        dst.close()
        tar.add(copy, "data/veille_bourse.db", filter=_anonymous)
        for name in FILES:
            if (base / name).exists():
                tar.add(base / name, name, filter=_anonymous)
    return buffer.getvalue()


def _anonymous(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def unpack(blob: bytes, dest: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        tar.extractall(dest, filter="data")
    conn = sqlite3.connect(dest / "data/veille_bourse.db")
    ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
    conn.close()
    if ok != "ok":
        raise RuntimeError("base restaurée abîmée")


def restore(dest: Path = BASE) -> str:
    """Return the commit restored. Any failure stops the run: an empty state must never replace the real one."""
    git("fetch", "--depth=1", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
    sha = git("rev-parse", f"refs/remotes/origin/{BRANCH}").decode().strip()
    unpack(cipher().decrypt(git("show", f"{sha}:etat.enc")), dest)
    return sha


def save(previous: str = "") -> str:
    """Replace the branch by ONE commit (no growth), only if nobody else changed it. Keeps yesterday's copy too."""
    entries = {"etat.enc": git("hash-object", "-w", "--stdin", data=cipher().encrypt(pack())).decode().strip()}
    # The only readable files of this branch: figures of the system block, and the news page (title, source, time, link).
    for name in PUBLIC:
        if (BASE / "data" / name).exists():
            entries[name] = git("hash-object", "-w", "--stdin", data=(BASE / "data" / name).read_bytes()).decode().strip()
    daily = f"jour-{datetime.now(timezone.utc):%u}.enc"  # seven rolling daily copies
    if previous:
        for line in git("ls-tree", previous).decode().splitlines():
            meta, name = line.split("\t")
            if name.startswith("jour-"):
                entries[name] = meta.split()[2]
    stamp = f"{datetime.now(timezone.utc):%Y-%m-%d}"
    last = git("log", "-1", "--format=%B", previous).decode().strip() if previous else ""
    if daily not in entries or last != f"etat {stamp}":
        entries[daily] = entries["etat.enc"]
    tree = git("mktree", data="".join(f"100644 blob {sha}\t{n}\n" for n, sha in sorted(entries.items())).encode())
    commit = git("commit-tree", tree.decode().strip(), "-m", f"etat {stamp}").decode().strip()
    git("push", f"--force-with-lease=refs/heads/{BRANCH}:{previous}", "origin", f"{commit}:refs/heads/{BRANCH}")
    return commit


if __name__ == "__main__":
    if sys.argv[1:] == ["recuperer"]:
        restore(BASE / "recuperation")
        print("Historique complet copié dans recuperation/")
    elif sys.argv[1:] == ["premier-envoi"]:
        save()
        print("État initial envoyé (chiffré).")
    else:
        sys.exit("usage : python etat.py recuperer")
