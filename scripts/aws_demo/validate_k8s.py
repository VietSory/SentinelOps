"""Fail-closed strict validation against pinned Kubernetes 1.36.0 OpenAPI v2."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Iterable

from jsonschema import Draft7Validator
import yaml

SPEC_VERSION = '1.36.0'
SPEC_URL = 'https://raw.githubusercontent.com/kubernetes/kubernetes/v1.36.0/api/openapi-spec/swagger.json'
SPEC_SHA256 = 'dcede2063da1d7ad62ecb5af8adb6d7fabd0b52385a7fa0048afb491dac90450'
SPEC_ENV = 'SENTINELOPS_K8S_136_SPEC'


def _strict_schema(node):
    if isinstance(node, list):
        return [_strict_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {k: _strict_schema(v) for k, v in node.items()}
    if out.get('x-kubernetes-int-or-string') or (out.get('type') == 'string' and out.get('format') == 'int-or-string'):
        out['type'] = ['integer', 'string']
        out.pop('format', None)
    if (out.get('type') == 'object' or 'properties' in out) and 'properties' in out:
        if 'additionalProperties' not in out and not out.get('x-kubernetes-preserve-unknown-fields'):
            out['additionalProperties'] = False
    return out


def _load_spec(spec_path: Path | str | None = None) -> tuple[dict, dict[tuple[str, str], str]]:
    raw_path = spec_path if spec_path is not None else os.environ.get(SPEC_ENV)
    if not raw_path:
        raise ValueError(f'Kubernetes {SPEC_VERSION} OpenAPI spec required (--k8s-schema/--spec or {SPEC_ENV})')
    path = Path(raw_path)
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != SPEC_SHA256:
        raise ValueError(f'Kubernetes {SPEC_VERSION} spec SHA-256 mismatch: expected {SPEC_SHA256}, got {digest}')
    raw = json.loads(payload.decode('utf-8'))
    defs = _strict_schema(raw['definitions'])
    gvk_map: dict[tuple[str, str], str] = {}
    for name, schema in raw['definitions'].items():
        for entry in schema.get('x-kubernetes-group-version-kind', ()):
            group, version, kind = entry['group'], entry['version'], entry['kind']
            api_version = f'{group}/{version}' if group else version
            gvk_map[(api_version, kind)] = name
    return defs, gvk_map


def validate_files(files: Iterable[Path], *, spec_path: Path | str | None = None) -> int:
    """Validate every YAML document in ``files`` strictly against Kubernetes 1.36.0."""
    paths = [Path(p) for p in files]
    if not paths:
        raise ValueError('No YAML files provided for Kubernetes validation')
    defs, gvk_map = _load_spec(spec_path)
    validators: dict[str, Draft7Validator] = {}
    count = 0
    for path in paths:
        docs = list(yaml.safe_load_all(path.read_text(encoding='utf-8')))
        for index, doc in enumerate(docs):
            if doc is None:
                continue
            if not isinstance(doc, dict):
                raise ValueError(f'{path}[{index}]: expected mapping document')
            api_version, kind = doc.get('apiVersion'), doc.get('kind')
            if not isinstance(api_version, str) or not isinstance(kind, str):
                raise ValueError(f'{path}[{index}]: missing string apiVersion or kind')
            defn = gvk_map.get((api_version, kind))
            if defn is None:
                raise ValueError(f'{path}[{index}]: unknown Kubernetes {SPEC_VERSION} schema {api_version}/{kind}')
            validator = validators.get(defn)
            if validator is None:
                validator = Draft7Validator({'$ref': f'#/definitions/{defn}', 'definitions': defs})
                validators[defn] = validator
            error = next(validator.iter_errors(doc), None)
            if error is not None:
                location = '.'.join(str(part) for part in error.absolute_path) or '<root>'
                raise ValueError(f'{path}[{index}] ({api_version}/{kind}) at {location}: {error.message}')
            count += 1
    if count == 0:
        raise ValueError('No Kubernetes documents found to validate')
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', type=Path, help=f'Path to pinned Kubernetes {SPEC_VERSION} swagger.json (or set {SPEC_ENV})')
    parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args()
    count = validate_files(args.files, spec_path=args.spec)
    print(f'Validated {count} resources strictly against Kubernetes {SPEC_VERSION} OpenAPI')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
