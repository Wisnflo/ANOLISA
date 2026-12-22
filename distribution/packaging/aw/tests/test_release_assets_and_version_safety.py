"""Regression tests for AW release asset verification, version checks, and copy safety."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


AW_PACKAGING_DIR = Path(__file__).resolve().parents[1]
if str(AW_PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(AW_PACKAGING_DIR))

import common as aw_common  # noqa: E402
import package as aw_package  # noqa: E402
import release_version as aw_release_version  # noqa: E402
import sdk_candidate as aw_sdk_candidate  # noqa: E402
import verify_release_assets as aw_verify  # noqa: E402


class TestCommonCopyAndTimeoutSafety(unittest.TestCase):
    def test_copy_file_rejects_symlinks_and_cleans_up_on_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "src.bin"
            src.write_bytes(b"a" * (2 * 1024 * 1024))
            link_src = root / "link.bin"
            link_src.symlink_to(src)

            cancel = aw_common.Cancellation()
            with self.assertRaisesRegex(ValueError, "symlink source"):
                aw_common.copy_file(link_src, root / "out1.bin", cancel, 0o644)

            outside = root / "outside.bin"
            outside.write_bytes(b"keep")
            link_dst = root / "dst-link.bin"
            link_dst.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symlink destination"):
                aw_common.copy_file(src, link_dst, cancel, 0o644)
            self.assertEqual(outside.read_bytes(), b"keep")

            # Simulate cancellation mid-copy: partial destination must be removed.
            class CancelAfterFirstCheck(aw_common.Cancellation):
                def __init__(self) -> None:
                    super().__init__()
                    self.calls = 0

                def check(self) -> None:
                    self.calls += 1
                    if self.calls >= 2:
                        raise aw_common.Cancelled("interrupted")

            partial_dst = root / "partial.bin"
            with self.assertRaises(aw_common.Cancelled):
                aw_common.copy_file(src, partial_dst, CancelAfterFirstCheck(), 0o644)
            self.assertFalse(partial_dst.exists())

    def test_run_rejects_non_positive_timeout(self) -> None:
        cancel = aw_common.Cancellation()
        with self.assertRaisesRegex(ValueError, "timeout must be positive"):
            aw_common.run(["true"], Path.cwd(), cancel, seconds=0)
        with self.assertRaisesRegex(ValueError, "timeout must be positive"):
            aw_common.run(["true"], Path.cwd(), cancel, seconds=True)


class TestReleaseVersionSafety(unittest.TestCase):
    def _build_fake_repo(self, root: Path, version: str = "0.5.0") -> None:
        cli_dir = root / "src/aw/crates/aw-cli"
        cli_dir.mkdir(parents=True)
        (cli_dir / "Cargo.toml").write_text(
            f'[package]\nname = "aw-cli"\nversion = "{version}"\n',
            encoding="utf-8",
        )
        for provider in aw_release_version.BUNDLED_PROVIDER_DIRS:
            pdir = root / provider
            pdir.mkdir(parents=True)
            (pdir / "Cargo.toml").write_text(
                f'[package]\nname = "prov"\nversion = "{version}"\n',
                encoding="utf-8",
            )
        for kind, _, directory in aw_sdk_candidate.SDK_PACKAGES:
            sdir = root / directory
            sdir.mkdir(parents=True, exist_ok=True)
            if kind == "npm":
                (sdir / "package.json").write_text(
                    json.dumps({"name": "pkg", "version": version}),
                    encoding="utf-8",
                )
            else:
                (sdir / "pyproject.toml").write_text(
                    f'[project]\nname = "pkg"\nversion = "{version}"\n',
                    encoding="utf-8",
                )

    def test_release_version_reads_utf8_and_rejects_symlinks_and_malformed_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self._build_fake_repo(root, "0.5.0")
            self.assertEqual(aw_release_version.release_version(root), "0.5.0")

            # Malformed non-dict [package] raises ValueError instead of TypeError
            cli_toml = root / "src/aw/crates/aw-cli/Cargo.toml"
            cli_toml.write_text('package = "broken"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing \\[package\\] table"):
                aw_release_version.release_version(root)

            # Symlinked Cargo.toml rejected
            outside = root / "outside.toml"
            outside.write_text('[package]\nname = "aw-cli"\nversion = "0.5.0"\n', encoding="utf-8")
            cli_toml.unlink()
            cli_toml.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symlinked manifest"):
                aw_release_version.release_version(root)


class TestVerifyReleaseAssetsSafety(unittest.TestCase):
    def _make_tar_with_receipt(self, path: Path, archive_root: str, record: str, payload: bytes) -> None:
        with tarfile.open(path, "w:gz") as tar:
            info = tarfile.TarInfo(name=f"{archive_root}/{record}")
            info.size = len(payload)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(payload))

    def test_verify_rejects_symlink_receipt_and_malformed_native_receipt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            asset_dir = root / "assets"
            asset_dir.mkdir()
            outside = root / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            (asset_dir / "sdk-candidate.json").symlink_to(outside)

            with self.assertRaisesRegex(ValueError, "symlinked SDK candidate receipt"):
                aw_verify.verify(asset_dir, "a" * 40, "0.5.0")

            # Valid receipt with empty SDK packages list, malformed native receipt JSON
            (asset_dir / "sdk-candidate.json").unlink()
            candidate = "a" * 40
            version = "0.5.0"
            (asset_dir / "sdk-candidate.json").write_text(
                json.dumps({"commit": candidate, "packages": []}),
                encoding="utf-8",
            )
            first_component = next(iter(aw_package.COMPONENTS.values()))
            archive_root = f"{first_component}-{version}-linux-x86_64"
            record = "share/doc/aw/source.json" if first_component == "aw-core" else "package.json"
            self._make_tar_with_receipt(
                asset_dir / f"{archive_root}.tar.gz",
                archive_root,
                record,
                b"{not-valid-json",
            )
            # Only test when sdk_records accepts the receipt or raises ValueError cleanly
            with self.assertRaises(ValueError):
                aw_verify.verify(asset_dir, candidate, version)

    def test_cli_reports_clean_error_on_missing_arguments(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(AW_PACKAGING_DIR / "verify_release_assets.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ERROR:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
