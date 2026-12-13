"""Copy finished index shards off a running Kaggle session, so a lost session loses nothing.

Runs on the Studio next to an interactive Kaggle build in shard mode (build_rag_index.sh
SHARDS=1). Every few minutes it reads the build's index files, downloads each shard they
list that is not here yet, checks its sha256, and only then records it in the local index.
So the local copy is always a valid shard dir: load it with scripts/load_shards.py, or, if
the Kaggle session dies, upload plan.json and index-p*.jsonl to a new session's
/kaggle/working/shards and start the build again: it continues after the last shard.

The Jupyter URL (with ?token=...) comes from env CFI_KAGGLE_URL only; it is never printed
or written. Ends when the build has finished (rag_index/SHA256SUMS) or stopped at its time
limit (rag_index/PARTIAL) and everything is copied, or after the session has been
unreachable for --give-up-min minutes.

  CFI_KAGGLE_URL='...' python ai/kaggle/pull_shards.py --dest ~/cfi/kaggle_shards
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def endpoint() -> tuple[str, str]:
    u = urllib.parse.urlsplit(os.environ.get("CFI_KAGGLE_URL", ""))
    token = urllib.parse.parse_qs(u.query).get("token", [""])[0]
    if not (u.scheme and u.netloc and token):
        raise SystemExit("set CFI_KAGGLE_URL to the notebook's Jupyter URL (with ?token=...)")
    return f"{u.scheme}://{u.netloc}", token


class Remote:
    def __init__(self, base: str, token: str):
        self.base, self.token = base, token

    def url(self, path: str) -> str:
        return f"{self.base}/files/{urllib.parse.quote(path)}?token={self.token}"

    def get(self, path: str) -> bytes | None:
        """The file's bytes, or None if it does not exist (yet)."""
        try:
            with urllib.request.urlopen(self.url(path), timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 and self.alive():
                return None
            raise ConnectionError(f"HTTP {e.code}") from None

    def alive(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base}/api/status?token={self.token}", timeout=30):
                return True
        except Exception:
            return False

    def download(self, path: str, dest: Path) -> str:
        """Streams a file to dest; returns its sha256."""
        h = hashlib.sha256()
        try:
            with urllib.request.urlopen(self.url(path), timeout=600) as r, open(dest, "wb") as f:
                while chunk := r.read(1 << 20):
                    h.update(chunk)
                    f.write(chunk)
        except urllib.error.HTTPError as e:
            raise ConnectionError(f"HTTP {e.code}") from None
        return h.hexdigest()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def pull_once(remote: Remote, dest: Path, procs: int = 8) -> dict:
    """One pass. Returns {"new": shards copied now, "have": shards here, "done": build ended}."""
    dest.mkdir(parents=True, exist_ok=True)
    plan = remote.get("shards/plan.json")
    if plan is not None:
        write_atomic(dest / "plan.json", plan)
        procs = len(json.loads(plan).get("groups") or []) or procs
    new = have = 0
    for p in range(procs):
        raw = remote.get(f"shards/index-p{p}.jsonl")
        if raw is None:
            continue
        kept = []
        for line in raw.decode().splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            f = dest / e["file"]
            if not (f.exists() and f.stat().st_size and sha256(f) == e["sha256"]):
                part = dest / (e["file"] + ".part")
                got = remote.download(f"shards/{e['file']}", part)
                if got != e["sha256"]:
                    part.unlink(missing_ok=True)
                    print(f"{e['file']}: sha256 mismatch, will retry", flush=True)
                    break                      # keep the index in order: stop at the first gap
                os.replace(part, f)
                new += 1
                print(f"copied {e['file']} ({e['points']} points)", flush=True)
            kept.append(line)
            have += 1
        # The local index lists only shards that are here and verified.
        write_atomic(dest / f"index-p{p}.jsonl", ("\n".join(kept) + "\n").encode() if kept else b"")
    ended = None
    for marker in ("rag_index/SHA256SUMS", "rag_index/PARTIAL"):
        if remote.get(marker) is not None:
            ended = marker
    if ended:
        for name in ("index_manifest.json", "SHA256SUMS", "PARTIAL", "LICENSE-ODbL"):
            data = remote.get(f"rag_index/{name}")
            if data is not None:
                (dest / "rag_index").mkdir(exist_ok=True)
                write_atomic(dest / "rag_index" / name, data)
    return {"new": new, "have": have, "done": ended}


def push(title: str, msg: str) -> None:
    try:
        from ops.notify import send
        send(title, msg)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", type=Path, required=True)
    ap.add_argument("--interval", type=float, default=300)
    ap.add_argument("--give-up-min", type=float, default=30)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    remote = Remote(*endpoint())
    down_since = None
    while True:
        try:
            r = pull_once(remote, a.dest)
            down_since = None
            print(time.strftime("%H:%M:%S"), f"{r['have']} shards here ({r['new']} new)", flush=True)
            if r["done"]:
                ok = r["done"].endswith("SHA256SUMS")
                push("CFI index shards", f"all {r['have']} shards copied to the Studio"
                     + ("" if ok else "; the build stopped at its time limit, start it again to continue"))
                return 0
        except (ConnectionError, OSError) as e:
            down_since = down_since or time.time()
            print(time.strftime("%H:%M:%S"), "Kaggle unreachable:", type(e).__name__, str(e)[:80], flush=True)
            if time.time() - down_since > a.give_up_min * 60:
                push("CFI index shards", "Kaggle session unreachable; shards copied so far are on the Studio")
                return 2
        if a.once:
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
