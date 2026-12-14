"""Talk to a Kaggle notebook session from the laptop through its Jupyter server URL.

The URL (with ?token=...) comes from env CFI_KAGGLE_URL only; it is never printed or written.
  python ai/kaggle/kexec.py kernels                 # list kernels
  python ai/kaggle/kexec.py cat build_status.json   # read a file under /kaggle/working
  python ai/kaggle/kexec.py ls rag_index
  python ai/kaggle/kexec.py put LOCAL REMOTE        # upload a text file to /kaggle/working/REMOTE
  python ai/kaggle/kexec.py run 'print(1)'          # run code in the (first) kernel; needs websocket-client
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
import uuid


def endpoint() -> tuple[str, str]:
    url = os.environ.get("CFI_KAGGLE_URL", "")
    u = urllib.parse.urlsplit(url)
    token = urllib.parse.parse_qs(u.query).get("token", [""])[0]
    if not (u.scheme and u.netloc and token):
        raise SystemExit("set CFI_KAGGLE_URL to the notebook's Jupyter URL (with ?token=...)")
    return f"{u.scheme}://{u.netloc}", token


def _scrub(text: str) -> str:
    try:
        return text.replace(endpoint()[1], "<token>")
    except SystemExit:
        return text


def api(path: str, method: str = "GET", body: dict | None = None, timeout: float = 30):
    base, token = endpoint()
    sep = "&" if "?" in path else "?"
    req = urllib.request.Request(f"{base}{path}{sep}token={token}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except Exception as e:  # never let the token reach a traceback or log
        raise RuntimeError(_scrub(f"{type(e).__name__}: {e}")) from None
    return json.loads(raw) if raw else None


def kernels() -> list[dict]:
    return api("/api/kernels")


def cat(rel: str) -> str:
    return api(f"/api/contents/{urllib.parse.quote(rel)}?type=file&format=text")["content"]


def ls(rel: str = "") -> list[dict]:
    return api(f"/api/contents/{urllib.parse.quote(rel)}")["content"]


def put(local: str, remote: str) -> None:
    """Text files as text; anything else (e.g. a .tar.gz code bundle) as base64."""
    data = open(local, "rb").read()
    try:
        body = {"type": "file", "format": "text", "content": data.decode("utf-8")}
    except UnicodeDecodeError:
        import base64
        body = {"type": "file", "format": "base64", "content": base64.b64encode(data).decode("ascii")}
    api(f"/api/contents/{urllib.parse.quote(remote)}", "PUT", body, timeout=300)


def run(code: str, timeout: float = 120) -> str:
    import websocket  # websocket-client
    base, token = endpoint()
    kid = kernels()[0]["id"]
    ws = websocket.create_connection(
        f"{base.replace('http', 'ws', 1)}/api/kernels/{kid}/channels?token={token}", timeout=timeout)
    msg_id = uuid.uuid4().hex
    ws.send(json.dumps({
        "header": {"msg_id": msg_id, "username": "cfi", "session": uuid.uuid4().hex,
                   "msg_type": "execute_request", "version": "5.3"},
        "parent_header": {}, "metadata": {}, "channel": "shell",
        "content": {"code": code, "silent": False, "store_history": False,
                    "user_expressions": {}, "allow_stdin": False, "stop_on_error": True}}))
    out = []
    try:
        while True:
            m = json.loads(ws.recv())
            if m.get("parent_header", {}).get("msg_id") != msg_id:
                continue
            t, c = m["msg_type"], m["content"]
            if t == "stream":
                out.append(c["text"])
            elif t in ("execute_result", "display_data"):
                out.append(c["data"].get("text/plain", "") + "\n")
            elif t == "error":
                out.append(f"{c['ename']}: {c['evalue']}\n")
            elif t == "status" and c["execution_state"] == "idle":
                break
    finally:
        ws.close()
    return _scrub("".join(out))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "kernels":
            for k in kernels():
                print(k["name"], k["execution_state"], k["last_activity"])
        elif cmd == "cat":
            print(cat(args[0]), end="")
        elif cmd == "ls":
            for c in ls(args[0] if args else ""):
                print(c["type"][0], c.get("size") or "", c["name"])
        elif cmd == "put":
            put(args[0], args[1])
            print("uploaded", args[1])
        elif cmd == "run":
            print(run(args[0]), end="")
        else:
            print(__doc__)
            return 2
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
