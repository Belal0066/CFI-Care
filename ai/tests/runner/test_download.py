"""LR-S04: the downloader fails early (gated access, disk) before fetching anything."""
from __future__ import annotations

import sys
from collections import namedtuple
from pathlib import Path

AI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AI))

from runner import download  # noqa: E402
from runner.profile import load_profile  # noqa: E402


class FakeApi:
    def __init__(self, denied=()):
        self.denied = set(denied)
        self.calls = []

    def auth_check(self, repo, token=None):
        self.calls.append(("auth", repo))
        if repo in self.denied:
            raise PermissionError("403")

    def model_info(self, repo, revision=None):
        self.calls.append(("info", repo, revision))


def test_gated_model_without_token_is_refused(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    problems = download.probe_access(load_profile("rag_max_h100").models(), FakeApi())
    assert any("gated, and HF_TOKEN is not set" in p for p in problems)


def test_licence_not_accepted_is_named(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "x")
    models = load_profile("rag_4b_bf16").models()
    problems = download.probe_access(models, FakeApi(denied={"google/medgemma-1.5-4b-it"}))
    assert problems and "accept the licence" in problems[0]


def test_open_models_are_checked_at_the_pinned_revision(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    api = FakeApi()
    assert download.probe_access(load_profile("doc2fhir_smoke_small_gpu").models(), api) == []
    assert ("info", "PaddlePaddle/PaddleOCR-VL-1.5", "c58f4eb0888f3eef2be7a5e9b093476b27f4af51") in api.calls


def test_refuses_when_disk_is_short(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setattr(download, "probe_access", lambda models, api: [])
    monkeypatch.setattr(download, "is_local", lambda m: False)
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(download.shutil, "disk_usage", lambda p: Usage(10e9, 9e9, 1e9))
    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "HfApi", lambda: None)
    assert download.main(["doc2fhir_smoke_small_gpu"]) == 4
    assert "refusing" in capsys.readouterr().err
