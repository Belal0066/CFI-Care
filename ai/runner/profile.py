"""Run profiles: which engines and models a session uses (PLAN-LR LR-P01).

A profile is one YAML file in ai/profiles/. Switching a model is an edit to a
profile, never a code change. Shared blocks (the retrieval stack, the service
ports of each system) live in ai/profiles/_shared/ and are pulled in with
`uses:`; a profile may not override a shared block, so every RAG profile runs
the same retrieval stack and only the generator varies.

Values in `app_env` may reference engines, services and shared blocks:
    ${engines.<role>.base_url}     http://host:port
    ${engines.<role>.openai_url}   http://host:port/v1
    ${engines.<role>.served_name}  model name the server answers to
    ${engines.<role>.port} / .max_context
    ${services.<name>.url} / .port
    ${retrieval.<key>}
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROFILES_DIR = Path(__file__).resolve().parents[1] / "profiles"
SHARED_DIR = PROFILES_DIR / "_shared"
_SHA = re.compile(r"^[0-9a-f]{40}$")
_REF = re.compile(r"\$\{([a-z_]+)\.([A-Za-z0-9_\-]+)(?:\.([a-z_]+))?\}")


class ProfileError(ValueError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelRef(_Strict):
    repo: str
    revision: str
    # Exact files to fetch (GGUF). Empty = the whole snapshot at `revision`.
    files: list[str] = Field(default_factory=list)
    # Expected sha256 per file, checked after download when given.
    sha256: dict[str, str] = Field(default_factory=dict)
    served_name: Optional[str] = None
    gated: bool = False
    disk_gb: float

    @field_validator("revision")
    @classmethod
    def _pinned(cls, value: str) -> str:
        if not _SHA.match(value):
            raise ValueError(f"revision must be a 40-hex commit sha, not {value!r} (no branches or 'latest')")
        return value

    @model_validator(mode="after")
    def _hashes_cover_files(self) -> "ModelRef":
        unknown = set(self.sha256) - set(self.files)
        if unknown:
            raise ValueError(f"sha256 given for files not listed in files: {sorted(unknown)}")
        return self


class Engine(_Strict):
    engine: Literal["vllm", "llamacpp", "stub"]
    model: Optional[ModelRef] = None
    precision: str
    max_context: int
    # GPU memory: a fraction of the device (vLLM --gpu-memory-utilization) or
    # an absolute budget in GiB, converted to a fraction for the GPU at hand.
    # The rtx2070 profiles use GiB so the 8 GB budget is the same anywhere.
    gpu_memory_utilization: Optional[float] = None
    gpu_memory_gib: Optional[float] = None
    n_gpu_layers: Optional[int] = None
    host: str = "127.0.0.1"
    port: int
    health_path: str
    flags: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    stub_kind: Optional[str] = None
    # Filled by the loader: the role name under `engines:`.
    role: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> "Engine":
        if self.engine == "stub":
            if not self.stub_kind:
                raise ValueError("stub engines need stub_kind")
            return self
        if self.model is None:
            raise ValueError(f"{self.engine} engines need a model")
        if self.engine == "vllm":
            if (self.gpu_memory_utilization is None) == (self.gpu_memory_gib is None):
                raise ValueError("vllm engines need exactly one of gpu_memory_utilization or gpu_memory_gib")
            if self.gpu_memory_utilization is not None and not 0 < self.gpu_memory_utilization <= 0.98:
                raise ValueError("gpu_memory_utilization must be in (0, 0.98]")
            if not self.model.served_name:
                raise ValueError("vllm engines need model.served_name")
        if self.engine == "llamacpp":
            if len([f for f in self.model.files if f.endswith(".gguf") and "mmproj" not in f]) != 1:
                raise ValueError("llamacpp engines need exactly one non-mmproj .gguf in model.files")
            if self.n_gpu_layers is None:
                raise ValueError("llamacpp engines need n_gpu_layers")
        return self

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def openai_url(self) -> str:
        return f"{self.base_url}/v1"

    @property
    def served_name(self) -> str:
        if self.engine == "stub":
            return f"stub-{self.stub_kind}"
        if self.model.served_name:
            return self.model.served_name
        return self.model_file

    @property
    def model_file(self) -> str:
        """The main GGUF file (llamacpp)."""
        return next(f for f in self.model.files if f.endswith(".gguf") and "mmproj" not in f)

    @property
    def mmproj_file(self) -> Optional[str]:
        return next((f for f in (self.model.files if self.model else []) if "mmproj" in f), None)


class Service(_Strict):
    host: str = "127.0.0.1"
    port: int
    health_path: str
    # Stub server that can stand in for this service (runner/stubs.py), and
    # whether the stub is the only implementation (e.g. the delivery target).
    stub_kind: Optional[str] = None
    always_stub: bool = False

    @model_validator(mode="after")
    def _stub_named(self) -> "Service":
        if self.always_stub and not self.stub_kind:
            raise ValueError("always_stub services need stub_kind")
        return self

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


class Shared(_Strict):
    """A block under profiles/_shared/: services, retrieval settings, app env."""
    name: str
    kind: Literal["services", "retrieval"]
    services: dict[str, Service] = Field(default_factory=dict)
    retrieval: dict[str, Any] = Field(default_factory=dict)
    app_env: dict[str, str] = Field(default_factory=dict)


class Profile(_Strict):
    name: str
    system: Literal["doc2fhir", "rag"]
    description: str
    # How results are labelled; rtx2070 profiles on other GPUs must say so.
    result_label: str
    target_gpu: str
    uses: list[str] = Field(default_factory=list)
    engines: dict[str, Engine]
    app_env: dict[str, str] = Field(default_factory=dict)
    # Shared services to replace with their stub (CPU smoke only).
    stub_services: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    # Resolved by load_profile.
    services: dict[str, Service] = Field(default_factory=dict)
    retrieval: dict[str, Any] = Field(default_factory=dict)
    source_path: str = ""

    def resolved_env(self) -> dict[str, str]:
        """app_env with every ${...} reference filled in."""
        return {key: self._fill(value) for key, value in self.app_env.items()}

    def _fill(self, value: str) -> str:
        def one(match: re.Match) -> str:
            scope, name, field = match.groups()
            if scope == "engines":
                if name not in self.engines:
                    raise ProfileError(f"{self.name}: unknown engine {name!r} in {value!r}")
                if field not in {"base_url", "openai_url", "served_name", "port", "max_context"}:
                    raise ProfileError(f"{self.name}: unknown engine field {field!r} in {value!r}")
                return str(getattr(self.engines[name], field))
            if scope == "services":
                if name not in self.services or field not in {"url", "port"}:
                    raise ProfileError(f"{self.name}: bad service reference {match.group(0)!r}")
                return str(getattr(self.services[name], field))
            if scope == "retrieval" and field is None:
                if name not in self.retrieval:
                    raise ProfileError(f"{self.name}: unknown retrieval key {name!r}")
                return str(self.retrieval[name])
            raise ProfileError(f"{self.name}: bad reference {match.group(0)!r}")

        return _REF.sub(one, str(value))

    def disk_gb(self) -> float:
        """Model weights on disk, retrieval embedders included."""
        engines = sum(e.model.disk_gb for e in self.engines.values() if e.model)
        retrieval = sum(float(v) for k, v in self.retrieval.items() if k.endswith("_disk_gb"))
        return round(engines + retrieval, 2)

    def models(self) -> list[ModelRef]:
        """Engine weights plus the retrieval embedders, so download fetches and checks both."""
        refs = [e.model for e in self.engines.values() if e.model]
        for kind in ("dense", "sparse"):
            repo = self.retrieval.get(f"{kind}_source_repo")
            if repo:
                refs.append(ModelRef(
                    repo=repo,
                    revision=self.retrieval[f"{kind}_source_revision"],
                    files=list(self.retrieval.get(f"{kind}_source_files") or []),
                    disk_gb=float(self.retrieval.get(f"{kind}_disk_gb", 0)),
                ))
        return refs


def _read_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise ProfileError(f"{path}: not a mapping")
    return data


def load_shared(name: str, shared_dir: Path = SHARED_DIR) -> Shared:
    path = shared_dir / f"{name}.yaml"
    if not path.exists():
        raise ProfileError(f"unknown shared block {name!r} ({path} not found)")
    block = Shared(**_read_yaml(path))
    if block.name != name:
        raise ProfileError(f"{path}: name {block.name!r} does not match the file name")
    return block


def load_profile(name_or_path: str | Path, profiles_dir: Path = PROFILES_DIR) -> Profile:
    path = Path(name_or_path)
    if not path.suffix:
        path = profiles_dir / f"{name_or_path}.yaml"
    if not path.exists():
        raise ProfileError(f"profile not found: {path}")
    data = _read_yaml(path)
    for role, engine in (data.get("engines") or {}).items():
        if isinstance(engine, dict):
            engine["role"] = role
    try:
        profile = Profile(**data)
    except Exception as exc:  # pydantic ValidationError, with the file named
        raise ProfileError(f"{path}: {exc}") from exc
    if profile.name != path.stem:
        raise ProfileError(f"{path}: name {profile.name!r} does not match the file name")

    shared_dir = path.parent / "_shared"
    env: dict[str, str] = {}
    for block_name in profile.uses:
        block = load_shared(block_name, shared_dir)
        if block.kind == "retrieval":
            if profile.retrieval:
                raise ProfileError(f"{path}: more than one retrieval block")
            profile.retrieval = dict(block.retrieval)
        profile.services.update(block.services)
        env.update(block.app_env)

    # Shared blocks win by refusal: a profile may not redefine their keys.
    clash = set(env) & set(profile.app_env)
    if clash:
        raise ProfileError(f"{path}: app_env redefines keys owned by a shared block: {sorted(clash)}")
    if profile.system == "rag" and not profile.retrieval:
        raise ProfileError(f"{path}: RAG profiles must use the shared retrieval block")
    if profile.system == "doc2fhir" and profile.retrieval:
        raise ProfileError(f"{path}: DOC2FHIR profiles do not use a retrieval block")
    profile.app_env = {**env, **profile.app_env}
    profile.source_path = str(path)

    for name in profile.stub_services:
        if name not in profile.services or not profile.services[name].stub_kind:
            raise ProfileError(f"{path}: stub_services names {name!r}, which has no stub_kind")
    _check_ports(profile)
    _check_ocr_pipeline(profile)
    profile.resolved_env()  # fail now on a bad reference, not at launch
    return profile


def _check_ports(profile: Profile) -> None:
    seen: dict[int, str] = {}
    endpoints = [(f"engine {r}", e.port) for r, e in profile.engines.items()]
    endpoints += [(f"service {n}", s.port) for n, s in profile.services.items()]
    for owner, port in endpoints:
        if port in seen:
            raise ProfileError(f"{profile.name}: port {port} used by {seen[port]} and {owner}")
        seen[port] = owner


def _check_ocr_pipeline(profile: Profile) -> None:
    """The OCR app's PaddleOCR pipeline asks vLLM for the model of its version by name."""
    if "ocr_app" not in profile.services or "ocr" not in profile.engines:
        return
    version = profile.app_env.get("OCR_PIPELINE_VERSION")
    if not version:
        raise ProfileError(f"{profile.name}: app_env needs OCR_PIPELINE_VERSION (PaddleOCR's default may not match the served model)")
    served = profile.engines["ocr"].served_name
    if not served.startswith(f"PaddleOCR-VL-{version.lstrip('v')}-"):
        raise ProfileError(f"{profile.name}: OCR_PIPELINE_VERSION {version} asks vLLM for a different model than {served!r}")


def list_profiles(profiles_dir: Path = PROFILES_DIR) -> list[str]:
    return sorted(p.stem for p in profiles_dir.glob("*.yaml"))
