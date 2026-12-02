"""Derive private C3 shared-proxy inputs offline; print only their SHA-256 hashes."""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def cutover():
    spec = importlib.util.spec_from_file_location(
        "_c3_shared_proxy_regeneration", ROOT / "scripts" / "prepare-gateway-cutover.py",
    )
    if spec is None or spec.loader is None:
        raise ValueError("cutover loader unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--sidecar", type=Path, required=True, help="Original uncompressed JSON bytes")
    parser.add_argument("--output-directory", type=Path, required=True, help="New private directory")
    args = parser.parse_args()
    try:
        paths = (args.manifest, args.sidecar, args.output_directory)
        if any(path.resolve().is_relative_to(ROOT.resolve()) for path in paths):
            raise ValueError("private inputs and outputs must stay outside the repository")
        manifest, sidecar = cutover().regenerate_shared_proxy_inputs(
            args.manifest.read_bytes(), args.sidecar.read_bytes(),
        )
        # Empty filename fixes the gzip header across output paths; mtime fixes time.
        packed = io.BytesIO()
        with gzip.GzipFile(fileobj=packed, mode="wb", filename="", mtime=0) as stream:
            stream.write(sidecar)
        transport = base64.b64encode(packed.getvalue())
        outputs = {
            "manifest.json": manifest,
            "binding-sidecar.json": sidecar,
            "binding-sidecar.gzip.b64": transport,
        }
        args.output_directory.mkdir(exist_ok=False)
        for name, data in outputs.items():
            with (args.output_directory / name).open("xb") as output:
                output.write(data)
    except (ValueError, KeyError, TypeError, OSError, UnicodeError):
        # Inputs, paths and parser diagnostics may contain secret-derived material.
        print("C3 shared proxy regeneration refused", file=sys.stderr)
        return 1
    print(json.dumps({name: hashlib.sha256(data).hexdigest()
                      for name, data in outputs.items()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
