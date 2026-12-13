"""Phone notifications through ntfy.sh (stdlib only, so it runs on the laptop, Studio and Kaggle).

The topic is a random private name kept outside git:
  env CFI_NTFY_TOPIC, else the first file that exists of
  ~/.config/cfi/ntfy_topic, $CFI_HOME/ntfy_topic, ~/cfi/ntfy_topic, /kaggle/working/.ntfy_topic.
No topic: nothing is sent. A failed send never raises: a notification must not break a job.
Send generic text only (job, phase, percent). Never data, ids, file names, hosts or tokens.

  python -m ops.notify "DOC2FHIR" "run finished"
  python -m ops.notify --new-topic        # writes a new random topic to ~/.config/cfi/ntfy_topic
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
import urllib.request
from pathlib import Path

SERVER = os.environ.get("CFI_NTFY_SERVER", "https://ntfy.sh")


def topic_files() -> list[Path]:
    home = Path.home()
    out = [home / ".config/cfi/ntfy_topic"]
    if os.environ.get("CFI_HOME"):
        out.append(Path(os.environ["CFI_HOME"]) / "ntfy_topic")
    out += [home / "cfi/ntfy_topic", Path("/kaggle/working/.ntfy_topic")]
    return out


def topic() -> str | None:
    if os.environ.get("CFI_NTFY_TOPIC"):
        return os.environ["CFI_NTFY_TOPIC"].strip()
    for f in topic_files():
        try:
            t = f.read_text().strip()
        except OSError:
            continue
        if t:
            return t
    return None


def _ascii(s: str) -> str:
    return s.encode("ascii", "replace").decode()   # HTTP headers must be latin-1


def send(title: str, message: str, priority: str = "default", tags: tuple[str, ...] = ()) -> bool:
    t = topic()
    if not t:
        return False
    headers = {"Title": _ascii(title)[:120], "Priority": priority}
    if tags:
        headers["Tags"] = ",".join(tags)
    req = urllib.request.Request(f"{SERVER}/{t}", data=message[:500].encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def new_topic(path: Path | None = None) -> str:
    path = path or Path.home() / ".config/cfi/ntfy_topic"
    t = "cfi-" + secrets.token_urlsafe(18).replace("_", "").replace("-", "")[:24].lower()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(t + "\n")
    path.chmod(0o600)
    return t


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Send a phone notification (ntfy.sh).")
    ap.add_argument("title", nargs="?")
    ap.add_argument("message", nargs="?")
    ap.add_argument("--priority", default="default", choices=["min", "low", "default", "high", "urgent"])
    ap.add_argument("--tags", default="")
    ap.add_argument("--new-topic", action="store_true")
    a = ap.parse_args(argv)
    if a.new_topic:
        print(new_topic())
        return 0
    if not (a.title and a.message):
        ap.error("title and message are required")
    ok = send(a.title, a.message, a.priority, tuple(t for t in a.tags.split(",") if t))
    print("sent" if ok else "not sent (no topic or no network)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
