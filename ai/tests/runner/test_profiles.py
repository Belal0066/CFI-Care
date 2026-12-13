"""LR-P01..P05: profiles load, are pinned, share one retrieval stack, build
correct launch commands, and drive the services' config with no code change."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

AI = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AI))

from runner.engines import gpu_fraction, launch_spec  # noqa: E402
from runner.profile import ProfileError, list_profiles, load_profile  # noqa: E402

REQUIRED = {
    "doc2fhir_max_h100", "doc2fhir_e4b_bf16", "doc2fhir_rtx2070", "rag_max_h100", "rag_4b_bf16",
    "rag_rtx2070", "doc2fhir_smoke_cpu", "rag_smoke_cpu", "doc2fhir_smoke_small_gpu", "rag_smoke_small_gpu",
}
FAKE_RESOLVE = lambda repo, f, rev: f"/cache/{repo}/{rev}/{f}"  # noqa: E731


def test_required_profiles_exist_and_load():
    assert REQUIRED <= set(list_profiles())
    for name in list_profiles():
        load_profile(name)


def test_every_model_is_pinned_to_a_commit():
    for name in list_profiles():
        for model in load_profile(name).models():
            assert len(model.revision) == 40 and model.revision != "main"


def test_rag_profiles_share_one_retrieval_stack():
    stacks = {json.dumps(load_profile(n).retrieval, sort_keys=True) for n in list_profiles() if n.startswith("rag_")}
    assert len(stacks) == 1
    env = {n: {k: v for k, v in load_profile(n).resolved_env().items() if k.startswith(("QDRANT", "RETRIEVAL", "RRF"))}
           for n in list_profiles() if n.startswith("rag_")}
    assert len({json.dumps(v, sort_keys=True) for v in env.values()}) == 1


def test_doc2fhir_profiles_share_the_pipeline_settings():
    keys = ("DOC2FHIR_STRUCTURED_PIPELINE_ENABLED", "DOC2FHIR_GATEWAY_GPU_MAX_CONCURRENCY")
    values = {tuple(load_profile(n).resolved_env()[k] for k in keys) for n in list_profiles() if n.startswith("doc2fhir_")}
    assert values == {("true", "1")}


def _request_context(engine) -> int:
    """Context of one request: llama.cpp splits --ctx-size across --parallel slots."""
    flags = [str(f) for f in (engine.flags or [])]
    slots = int(flags[flags.index("--parallel") + 1]) if engine.engine == "llamacpp" and "--parallel" in flags else 1
    return engine.max_context // slots


def test_doc2fhir_chunk_budget_fits_one_extractor_request():
    for n in list_profiles():
        if n.startswith("doc2fhir_"):
            prof = load_profile(n)
            budget = int(prof.resolved_env()["DOC2FHIR_LLM_CONTEXT_TOKENS"])
            assert budget <= _request_context(prof.engines["extractor"]), n


def test_rtx2070_profiles_are_labelled_as_config_emulation():
    for name in ("doc2fhir_rtx2070", "rag_rtx2070"):
        assert load_profile(name).result_label == "rtx2070-config-on-H100"


def test_small_gpu_smoke_runs_the_deployed_doc2fhir_models():
    # Same weights, revisions, quantisation and ports as the deployed profile. Only the serving
    # settings differ (2026-12-13 speed fix on the L4: one 8192-token extractor slot instead of
    # 2 x 2048, CUDA graphs on for OCR), so L4 numbers are for the same models, not the same flags.
    smoke, deployed = load_profile("doc2fhir_smoke_small_gpu"), load_profile("doc2fhir_rtx2070")
    serving = {"max_context", "flags"}
    assert {r: e.model_dump(exclude=serving) for r, e in smoke.engines.items()} == \
           {r: e.model_dump(exclude=serving) for r, e in deployed.engines.items()}


def _write(tmp_path, name, data, shared_from=AI / "profiles/_shared"):
    shutil.copytree(shared_from, tmp_path / "_shared", dirs_exist_ok=True)
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def _base(name="t"):
    return yaml.safe_load((AI / "profiles/rag_4b_bf16.yaml").read_text()) | {"name": name}


def test_branch_revision_is_rejected(tmp_path):
    data = _base()
    data["engines"]["generator"]["model"]["revision"] = "main"
    with pytest.raises(ProfileError, match="40-hex"):
        load_profile(_write(tmp_path, "t", data))


def test_profile_cannot_override_the_retrieval_block(tmp_path):
    data = _base()
    data["app_env"] = {"RETRIEVAL_TOP_K": "10"}
    with pytest.raises(ProfileError, match="owned by a shared block"):
        load_profile(_write(tmp_path, "t", data))


def test_rag_profile_must_use_retrieval(tmp_path):
    data = _base()
    data["uses"] = ["rag_services"]
    with pytest.raises(ProfileError, match="retrieval"):
        load_profile(_write(tmp_path, "t", data))


def test_port_clash_is_rejected(tmp_path):
    data = _base()
    data["engines"]["generator"]["port"] = 6333  # Qdrant's
    with pytest.raises(ProfileError, match="port 6333"):
        load_profile(_write(tmp_path, "t", data))


def test_unknown_reference_is_rejected(tmp_path):
    data = _base()
    data["app_env"] = {"X": "${engines.nope.base_url}"}
    with pytest.raises(ProfileError, match="unknown engine"):
        load_profile(_write(tmp_path, "t", data))


def test_vllm_needs_exactly_one_memory_setting(tmp_path):
    data = _base()
    data["engines"]["generator"]["gpu_memory_gib"] = 10
    with pytest.raises(ProfileError, match="exactly one"):
        load_profile(_write(tmp_path, "t", data))


def test_vllm_launch_command():
    spec = launch_spec(load_profile("rag_max_h100").engines["generator"])
    argv = spec.argv
    assert argv[1:3] == ["serve", "google/medgemma-27b-it"]
    assert argv[argv.index("--revision") + 1] == "2d3e00ea38b50018bf5dd3aa1009457cd2d5a48f"
    assert argv[argv.index("--gpu-memory-utilization") + 1] == "0.85"
    assert argv[argv.index("--dtype") + 1] == "bfloat16"
    assert argv[argv.index("--limit-mm-per-prompt") + 1] == '{"image":0}'
    assert spec.env["HF_HUB_OFFLINE"] == "1"
    assert spec.health_url == "http://127.0.0.1:8000/health"


def test_rtx2070_memory_budget_is_absolute():
    ocr = load_profile("doc2fhir_rtx2070").engines["ocr"]
    assert gpu_fraction(ocr, 8.0) == 0.35          # the deployed setting on 8 GiB
    assert gpu_fraction(ocr, 79.65) == pytest.approx(0.0352, abs=1e-4)  # same GiB on an H100
    with pytest.raises(ProfileError):
        gpu_fraction(ocr, None)


def test_llamacpp_launch_command_uses_local_files():
    spec = launch_spec(load_profile("rag_rtx2070").engines["generator"], resolve=FAKE_RESOLVE)
    argv = spec.argv
    assert argv[argv.index("-m") + 1].endswith("/medgemma-1.5-4b-it-Q6_K.gguf")
    assert argv[argv.index("--mmproj") + 1].endswith("/mmproj-F16.gguf")
    assert argv[argv.index("--ctx-size") + 1] == "16384"
    assert argv[argv.index("--n-gpu-layers") + 1] == "-1"
    # RAG audit A15/A13: the server answers to the name clients send; one slot owns the context.
    gen = load_profile("rag_rtx2070").engines["generator"]
    assert argv[argv.index("--alias") + 1] == gen.served_name
    assert argv[argv.index("--parallel") + 1] == "1"


def test_missing_gguf_fails_fast_without_downloading(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    with pytest.raises(ProfileError, match="download_models"):
        launch_spec(load_profile("rag_rtx2070").engines["generator"])


def test_stub_launch_command():
    spec = launch_spec(load_profile("rag_smoke_cpu").engines["generator"])
    assert spec.argv[1:4] == ["-m", "runner.stubs", "generator"]


# ------------------------------------------------------------------ P02 wiring

PROBE_RAG = """
import json
from src.shared.config import config
from src.retrieval.config import RetrieverConfig
r = RetrieverConfig()
print(json.dumps({"base": config.active_llm_base_url, "model": config.active_llm_model,
                  "qdrant": [config.qdrant_host, config.qdrant_port, config.qdrant_collection_name],
                  "mcp": config.mcp_server_url, "top_k": r.retrieval_top_k, "rrf": r.rrf_rank_constant,
                  "mode": r.retrieval_search_mode, "gating": r.retrieval_gating_mode}))
"""

PROBE_GATEWAY = """
import json
from gateway.config import GatewaySettings
s = GatewaySettings.from_env()
print(json.dumps({"ocr": s.ocr_base_url, "mapper": s.mapper_base_url, "model": s.structured_model_name,
                  "classifier": s.classifier_model_name, "ctx": s.llm_context_tokens,
                  "downstream": s.downstream_docfhir_url, "structured": s.structured_pipeline_enabled}))
"""


def _probe(code: str, cwd: Path, env: dict) -> dict:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("LLAMACPP", "QDRANT", "RETRIEVAL", "DOC2FHIR", "LLM_"))}
    out = subprocess.run([sys.executable, "-c", code], cwd=cwd, env={**clean, **env},
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("name", ["rag_max_h100", "rag_rtx2070"])
def test_rag_config_follows_the_profile(name):
    p = load_profile(name)
    got = _probe(PROBE_RAG, AI / "src/ai", {**p.resolved_env(), "PYTHONPATH": str(AI / "src/ai")})
    gen = p.engines["generator"]
    assert got["base"] == gen.base_url and got["model"] == gen.served_name
    assert got["qdrant"] == ["127.0.0.1", 6333, "mimic_demo_fhir"]
    assert got["mcp"] == "http://127.0.0.1:8002/mcp/sse"
    assert (got["top_k"], got["rrf"], got["mode"], got["gating"]) == (5, 60, "hybrid", "dense_topk")


@pytest.mark.parametrize("name", ["doc2fhir_max_h100", "doc2fhir_rtx2070"])
def test_gateway_config_follows_the_profile(name):
    p = load_profile(name)
    got = _probe(PROBE_GATEWAY, AI / "src/DOC2FHIR", {**p.resolved_env(), "PYTHONPATH": str(AI / "src/DOC2FHIR")})
    ext = p.engines["extractor"]
    assert got["mapper"] == ext.base_url and got["model"] == got["classifier"] == ext.served_name
    assert got["ocr"] == "http://127.0.0.1:7862" and got["ctx"] == 2048 and got["structured"] is True
    assert got["downstream"] == "http://127.0.0.1:3000/v1/docfhir/"


def test_ocr_pipeline_version_must_match_served_model(tmp_path):
    import shutil
    from runner.profile import PROFILES_DIR
    shutil.copytree(PROFILES_DIR, tmp_path / "p")
    f = tmp_path / "p/doc2fhir_smoke_small_gpu.yaml"
    f.write_text(f.read_text().replace("OCR_PIPELINE_VERSION: v1.5", "OCR_PIPELINE_VERSION: v1.8"))
    with pytest.raises(ProfileError, match="different model"):
        load_profile(f)


def test_paddleocr_vllm_engines_accept_per_request_processor_kwargs():
    """PaddleOCR sends mm_processor_kwargs per image; vLLM >= 0.34 rejects them unless trusted (L4 smoke 2026-12-12)."""
    for name in list_profiles():
        for role, eng in load_profile(name).engines.items():
            if eng.engine == "vllm" and eng.model.repo.startswith("PaddlePaddle/PaddleOCR-VL"):
                assert "--trust-request-mm-kwargs" in eng.flags, f"{name}: engine {role}"


def test_doc2fhir_gemma_extractors_do_not_think():
    """Thinking left the classifier's answer empty on every L4 smoke item (2026-12-12)."""
    for name in list_profiles():
        if not name.startswith("doc2fhir_"):
            continue
        p = load_profile(name)
        eng = p.engines.get("extractor")
        if eng is None or eng.model is None or not eng.model.repo.lower().startswith(("google/gemma-4", "unsloth/gemma-4")):
            continue
        flags = " ".join(eng.flags)
        assert ("--reasoning off" in flags) or ('"enable_thinking": false' in flags), name


def test_ocr_app_does_not_cap_region_output_at_128_tokens():
    """A 128-token cap per layout region cut every table on the L4 smoke (2026-12-12)."""
    for name in list_profiles():
        p = load_profile(name)
        if "ocr_app" in p.services and "ocr_app" not in p.stub_services:
            assert int(p.app_env.get("OPTION3_MAX_NEW_TOKENS", "128")) >= 2048, name


def test_ocr_engine_context_holds_a_region_prompt_plus_the_output_cap():
    """vLLM 0.34 returns 400 when prompt + max_tokens > max_model_len: a 4096 cap on a
    1536-token OCR engine failed every OCR request on the L4 (2026-12-12)."""
    region_prompt_tokens = 1400  # run 3: prompt + 128 fitted in 1536
    for name in list_profiles():
        p = load_profile(name)
        if "ocr_app" not in p.services or "ocr_app" in p.stub_services or "ocr" not in p.engines:
            continue
        cap = int(p.app_env.get("OPTION3_MAX_NEW_TOKENS", "128"))
        assert region_prompt_tokens + cap <= p.engines["ocr"].max_context, name


def test_rag_profiles_download_the_pinned_embedders():
    """RAG audit A02/A16: the embedders were never downloaded and FastEmbed took 'latest'."""
    for name in list_profiles():
        p = load_profile(name)
        if not p.retrieval:
            continue
        refs = {m.repo: m for m in p.models()}
        for kind in ("dense", "sparse"):
            ref = refs[p.retrieval[f"{kind}_source_repo"]]
            assert ref.revision == p.retrieval[f"{kind}_source_revision"], name
            assert any(f.endswith(".onnx") for f in ref.files), name
            assert p.resolved_env()[f"EMBED_{kind.upper()}_SOURCE_REVISION"] == ref.revision, name
