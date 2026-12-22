"""Require one version across the AW release binaries and SDK packages."""

import json
from pathlib import Path
import sys
import tomllib

from sdk_candidate import SDK_PACKAGES

BUNDLED_PROVIDER_DIRS = (
    "providers/agent-sec-core",
    "providers/tokenless",
)


def _read_toml_version(manifest: Path, table_name: str) -> str:
    if manifest.is_symlink():
        raise ValueError(f"refusing to read symlinked manifest: {manifest}")
    try:
        with manifest.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"cannot read manifest {manifest}: {error}") from error
    table = data.get(table_name)
    if not isinstance(table, dict):
        raise ValueError(f"missing [{table_name}] table in {manifest}")
    version = table.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"missing string version in {manifest}")
    return version


def _read_json_version(manifest: Path) -> str:
    if manifest.is_symlink():
        raise ValueError(f"refusing to read symlinked manifest: {manifest}")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read manifest {manifest}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"expected JSON object in {manifest}")
    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"missing string version in {manifest}")
    return version


def release_version(repo: Path) -> str:
    versions = {}
    crate_manifests = sorted((repo / "src/aw/crates").glob("*/Cargo.toml"))
    if not crate_manifests:
        raise ValueError("missing AW crate Cargo.toml manifests")
    provider_manifests = [
        repo / directory / "Cargo.toml" for directory in BUNDLED_PROVIDER_DIRS
    ]
    for manifest in [*crate_manifests, *provider_manifests]:
        versions[str(manifest.relative_to(repo))] = _read_toml_version(manifest, "package")
    for kind, _, directory in SDK_PACKAGES:
        if kind == "npm":
            version = _read_json_version(repo / directory / "package.json")
        else:
            version = _read_toml_version(repo / directory / "pyproject.toml", "project")
        versions[directory] = version
    if "src/aw/crates/aw-cli/Cargo.toml" not in versions:
        raise ValueError("missing src/aw/crates/aw-cli/Cargo.toml manifest")
    version = versions["src/aw/crates/aw-cli/Cargo.toml"]
    if any(value != version for value in versions.values()):
        raise ValueError(f"inconsistent AW release versions: {versions}")
    return version


if __name__ == "__main__":
    try:
        print(release_version(Path(__file__).resolve().parents[3]))
    except (OSError, ValueError) as error:
        sys.exit(f"ERROR: {error}")
