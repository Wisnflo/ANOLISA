"""Verify the entire AW asset set before publication or candidate promotion."""

import json
from pathlib import Path
import sys
import tarfile

from common import Cancellation, digest
from package import COMPONENTS
from sdk_candidate import sdk_records


def _ensure_regular_file(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to verify symlinked {label}: {path}")
    if not path.is_file():
        raise ValueError(f"missing {label}: {path}")


def verify(directory: Path, candidate: str, version: str) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"release asset directory must be a non-symlink directory: {directory}")
    receipt = directory / "sdk-candidate.json"
    _ensure_regular_file(receipt, "SDK candidate receipt")
    records = sdk_records(candidate, receipt)
    cancel = Cancellation()
    sums = {}
    for component in COMPONENTS.values():
        archive = f"{component}-{version}-linux-x86_64"
        name = f"{archive}.tar.gz"
        archive_path = directory / name
        _ensure_regular_file(archive_path, f"native archive {name}")
        record = "share/doc/aw/source.json" if component == "aw-core" else "package.json"
        with tarfile.open(archive_path, "r:gz") as tar:
            try:
                member = tar.getmember(f"{archive}/{record}")
            except KeyError as error:
                raise ValueError(f"missing native receipt {record} in {name}") from error
            if not member.isfile():
                raise ValueError(f"invalid native receipt in {name}")
            extracted = tar.extractfile(member)
            if extracted is None:
                raise ValueError(f"invalid native receipt in {name}")
            try:
                with extracted:
                    source = json.loads(extracted.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValueError(f"malformed native receipt JSON in {name}: {error}") from error
        if not isinstance(source, dict):
            raise ValueError(f"native receipt in {name} must be a JSON object")
        if (source.get("package_id"), source.get("version"), source.get("source_commit")) != (
            component, version, candidate,
        ):
            raise ValueError(f"native receipt mismatch in {name}")
        sums[name] = digest(archive_path, cancel)
    for row in records:
        name = row["file"]
        suffix = ".tgz" if row["kind"] == "npm" else ".whl"
        if Path(name).name != name or not name.endswith(suffix) or name in sums:
            raise ValueError(f"invalid SDK artifact name: {name}")
        artifact_path = directory / name
        _ensure_regular_file(artifact_path, f"SDK artifact {name}")
        if digest(artifact_path, cancel) != row["sha256"]:
            raise ValueError(f"SDK checksum mismatch: {name}")
        sums[name] = row["sha256"]
    sums[receipt.name] = digest(receipt, cancel)
    sha_path = directory / "SHA256SUMS"
    _ensure_regular_file(sha_path, "SHA256SUMS manifest")
    entries = list(directory.iterdir())
    for entry in entries:
        if entry.is_symlink() or not entry.is_file():
            raise ValueError(f"unexpected non-regular release asset: {entry.name}")
    if {p.name for p in entries} != {*sums, "SHA256SUMS"}:
        raise ValueError("unexpected release asset set")
    # The manifest also binds the native archives verified by the install job.
    expected = sorted(f"{value}  {name}" for name, value in sums.items())
    if sorted(sha_path.read_text(encoding="utf-8").splitlines()) != expected:
        raise ValueError("release asset checksums differ from SHA256SUMS")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("ERROR: usage: verify_release_assets.py DIRECTORY CANDIDATE VERSION")
    try:
        verify(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    except (OSError, ValueError, tarfile.TarError) as error:
        sys.exit(f"ERROR: {error}")
