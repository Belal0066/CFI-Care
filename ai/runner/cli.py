"""python -m runner <command>: inspect profiles from the shell.

  list                         profile names
  show <profile>               the resolved profile as YAML
  env <profile>                `export K=V` lines for the app processes
  argv <profile> [--gpu-gib N] launch command per engine (models must be local
                               for llamacpp unless --no-resolve)
  disk <profile>               disk the profile's models need, in GB
  check                        load every profile (non-zero exit on any error)
"""
from __future__ import annotations

import argparse
import shlex
import sys

import yaml

from .engines import launch_spec
from .profile import ProfileError, list_profiles, load_profile


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m runner", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["list", "show", "env", "argv", "disk", "check"])
    ap.add_argument("profile", nargs="?")
    ap.add_argument("--gpu-gib", type=float, default=None, help="GPU total memory, for gpu_memory_gib engines")
    ap.add_argument("--no-resolve", action="store_true", help="print GGUF file names instead of local paths")
    args = ap.parse_args(argv)

    try:
        if args.command == "list":
            print("\n".join(list_profiles()))
            return 0
        if args.command == "check":
            bad = 0
            for name in list_profiles():
                try:
                    p = load_profile(name)
                    print(f"ok   {name:28s} {p.system:8s} {p.disk_gb():6.1f} GB  {p.result_label}")
                except ProfileError as exc:
                    bad += 1
                    print(f"FAIL {name}: {exc}")
            return 1 if bad else 0
        if not args.profile:
            ap.error(f"{args.command} needs a profile name")
        profile = load_profile(args.profile)
        if args.command == "show":
            data = profile.model_dump(mode="json")
            data["resolved_env"] = profile.resolved_env()
            print(yaml.safe_dump(data, sort_keys=False))
        elif args.command == "env":
            for key, value in profile.resolved_env().items():
                print(f"export {key}={shlex.quote(value)}")
        elif args.command == "disk":
            print(profile.disk_gb())
        elif args.command == "argv":
            resolve = (lambda repo, f, rev: f"<hf:{repo}@{rev[:8]}/{f}>") if args.no_resolve else None
            for engine in profile.engines.values():
                spec = launch_spec(engine, args.gpu_gib, resolve) if resolve else launch_spec(engine, args.gpu_gib)
                env = " ".join(f"{k}={shlex.quote(v)}" for k, v in spec.env.items())
                print(f"[{spec.name}] health={spec.health_url}\n  {env} {shlex.join(spec.argv)}")
        return 0
    except ProfileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
