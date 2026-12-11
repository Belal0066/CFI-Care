"""LR-B05: run_llama_server.sh works in a clean clone.

The tracked env file is git-crypt ciphertext without the key, paths must not
point at one developer's home, and the run profile's env must win.
"""
import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

MAPPER = Path(__file__).resolve().parents[2] / "src/DOC2FHIR/Mapper"


def _gguf(path: Path) -> None:
    key, value = b"general.architecture", b"gemma4"
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 1)
                     + struct.pack("<Q", len(key)) + key + struct.pack("<I", 8)
                     + struct.pack("<Q", len(value)) + value)


@pytest.fixture
def mapper(tmp_path):
    root = tmp_path / "Mapper"
    shutil.copytree(MAPPER / "scripts", root / "scripts")
    shutil.copytree(MAPPER / "prompts", root / "prompts")
    (root / "config").mkdir()
    shutil.copy(MAPPER / "config/llama-server.env.example", root / "config")
    (root / "config/llama-server.env").write_bytes(b"\x00GITCRYPT\x00\x13\x37binary")
    model_dir = root / "models/unsloth-gemma-4-e4b-it-gguf"
    model_dir.mkdir(parents=True)
    _gguf(model_dir / "model.gguf")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    server = fake_bin / "llama-server"
    server.write_text('#!/usr/bin/env bash\n# gemma4\necho "ARGS $*"\n')
    server.chmod(0o755)
    return root, fake_bin


def _run(root, fake_bin, **env):
    full = {"PATH": f"{fake_bin}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/tmp"), **env}
    return subprocess.run(["bash", str(root / "scripts/run_llama_server.sh")],
                          capture_output=True, text=True, env=full, timeout=30)


def test_encrypted_env_falls_back_to_example(mapper):
    root, fake_bin = mapper
    out = _run(root, fake_bin)
    assert out.returncode == 0, out.stderr + out.stdout
    assert "git-crypt encrypted" in out.stderr
    assert f"-m {root}/models/unsloth-gemma-4-e4b-it-gguf/model.gguf" in out.stdout
    assert "--ctx-size 4096" in out.stdout


def test_profile_env_wins_over_file(mapper):
    root, fake_bin = mapper
    out = _run(root, fake_bin, PORT="9123", CTX_SIZE="8192", HOST="127.0.0.1")
    assert out.returncode == 0, out.stderr + out.stdout
    assert "--port 9123" in out.stdout and "--ctx-size 8192" in out.stdout
    assert "--host 127.0.0.1" in out.stdout


def test_example_has_no_home_paths():
    assert "/home/" not in (MAPPER / "config/llama-server.env.example").read_text()


def test_one_mapper_port(mapper):
    # LR-B07: 8070 everywhere (8080 is HAPI FHIR); MAPPER_PORT moves it.
    root, fake_bin = mapper
    assert "--port 8070" in _run(root, fake_bin).stdout
    assert "--port 8075" in _run(root, fake_bin, MAPPER_PORT="8075").stdout
    from gateway.config import GatewaySettings
    assert GatewaySettings().mapper_base_url.endswith(":8070")
