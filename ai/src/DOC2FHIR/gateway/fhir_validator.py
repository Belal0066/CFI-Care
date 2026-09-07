from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class FhirValidator:
    def __init__(self, schema_path: Path, validator_jar: Path | None = None, enable_jar: bool = False):
        self.schema_path = schema_path
        self.validator_jar = validator_jar
        self.enable_jar = enable_jar

    def validate_bundle(self, bundle: dict[str, Any]) -> ValidationResult:
        """Validate against the bundled FHIR R5 JSON schema.

        Fails closed: if `jsonschema` or the schema file is unavailable the result is
        NOT ok, so an unvalidated bundle is never reported as valid. Each entry is
        checked against its own resource definition so messages name the field.
        """
        errors: list[str] = []
        warnings: list[str] = []

        try:
            import jsonschema
        except ImportError:
            errors.append("jsonschema is not installed: FHIR validation could not run, bundle is unvalidated")
            return ValidationResult(ok=False, errors=errors, warnings=warnings)

        try:
            if getattr(self, "_schema", None) is None:
                self._schema = json.loads(self.schema_path.read_text())
            schema = self._schema
            definitions = schema["definitions"]
            validator_cls = jsonschema.validators.validator_for(schema)
            for idx, entry in enumerate(bundle.get("entry", []) or []):
                resource = entry.get("resource") if isinstance(entry, dict) else None
                if not isinstance(resource, dict):
                    errors.append(f"entry[{idx}]: no resource")
                    continue
                rtype = resource.get("resourceType")
                if rtype not in definitions:
                    errors.append(f"entry[{idx}]: unknown resourceType {rtype!r}")
                    continue
                sub = validator_cls({"$ref": f"#/definitions/{rtype}", "definitions": definitions})
                for err in sorted(sub.iter_errors(resource), key=lambda e: list(e.absolute_path)):
                    path = ".".join(str(p) for p in err.absolute_path) or "(root)"
                    errors.append(f"{rtype} {resource.get('id', idx)} {path}: {err.message[:200]}")
            if not errors:
                top = validator_cls(schema)
                for err in list(top.iter_errors(bundle))[:3]:
                    errors.append(f"Bundle {'.'.join(str(p) for p in err.absolute_path) or '(root)'}: {err.message[:200]}")
        except Exception as exc:
            errors.append(f"Schema validation failed: {str(exc)[:300]}")

        if self.enable_jar:
            if self.validator_jar and self.validator_jar.exists():
                errors.extend(self._run_hl7_validator(bundle))
            else:
                errors.append("HL7 validator is enabled but the jar was not found: bundle is not fully validated")

        return ValidationResult(ok=not errors, errors=errors, warnings=warnings)

    def _run_hl7_validator(self, bundle: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir) / "bundle.json"
            tmp_path.write_text(json.dumps(bundle))
            cmd = ["java", "-jar", str(self.validator_jar), str(tmp_path)]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if result.returncode != 0:
                    output = (result.stdout + "\n" + result.stderr).strip()
                    if output:
                        errors.append(output[:2000])
                    else:
                        errors.append("FHIR Validator failed with no output")
            except Exception as exc:
                errors.append(f"FHIR Validator error: {exc}")
        return errors
