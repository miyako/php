#!/usr/bin/env python3
"""Offline tests for Windows release selection, integrity, configuration, and packaging."""

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile


spec = importlib.util.spec_from_file_location("windows_package", Path(__file__).with_name("package.py"))
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)

spec = importlib.util.spec_from_file_location("windows_signing", Path(__file__).with_name("signing.py"))
signing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signing)


def pe(machine=0x8664):
    data = bytearray(160)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 132, machine)
    return bytes(data)


class ReleaseTests(unittest.TestCase):
    def metadata(self):
        return {
            "8.5": {"version": "8.5.12", "nts-vs17-x64": {"zip": {
                "path": "php-8.5.12-nts-Win32-vs17-x64.zip", "sha256": "a" * 64,
            }}},
        }, {"8": {"version": "8.5.12"}, "7": {"version": "7.4.33"}}

    def test_latest_and_exact_release_select_only_nts_x64(self):
        windows, php = self.metadata()
        for requested in ("latest", "8.5.12"):
            result = package.resolve(windows, php, requested)
            self.assertEqual(result["version"], "8.5.12")
            self.assertEqual(result["variant"], "nts-vs17-x64")
            self.assertEqual(result["sha256"], "a" * 64)

    def test_rebuilt_windows_release_suffix_is_accepted(self):
        windows, php = self.metadata()
        windows["8.5"]["version"] = "8.5.12-1"
        windows["8.5"]["nts-vs17-x64"]["zip"]["path"] = "php-8.5.12-1-nts-Win32-vs17-x64.zip"
        for requested in ("latest", "8.5.12"):
            result = package.resolve(windows, php, requested)
            self.assertEqual(result["version"], "8.5.12")
            self.assertTrue(result["url"].endswith("/php-8.5.12-1-nts-Win32-vs17-x64.zip"))
        php["8"]["version"] = "8.5.1"
        with self.assertRaisesRegex(ValueError, "refusing an older fallback"):
            package.resolve(windows, php, "latest")

    def test_windows_lag_does_not_silently_select_an_older_php(self):
        windows, php = self.metadata()
        php["8"]["version"] = "8.5.13"
        with self.assertRaisesRegex(ValueError, "refusing an older fallback"):
            package.resolve(windows, php, "latest")

    def test_ts_x86_prereleases_and_bad_hashes_are_rejected(self):
        for bad_variant in ("ts-vs17-x64", "nts-vs17-x86"):
            windows, php = self.metadata()
            windows["8.5"][bad_variant] = windows["8.5"].pop("nts-vs17-x64")
            with self.assertRaisesRegex(ValueError, "x64 NTS"):
                package.resolve(windows, php, "latest")
        windows, php = self.metadata()
        windows["8.5"]["nts-vs17-x64"]["zip"]["sha256"] = ""
        with self.assertRaises(ValueError):
            package.resolve(windows, php, "latest")
        with self.assertRaises(ValueError):
            package.resolve(windows, php, "8.6.0RC1")

    def test_archive_path_is_not_taken_on_trust(self):
        windows, php = self.metadata()
        windows["8.5"]["nts-vs17-x64"]["zip"]["path"] = "../php.exe"
        with self.assertRaisesRegex(ValueError, "archive path"):
            package.resolve(windows, php, "latest")


class ArchiveTests(unittest.TestCase):
    def test_windows_paths_cannot_escape_or_alias(self):
        for name in ("../escape", "..\\escape", "C:/escape", "/escape", "dir/file:stream", "dir./file"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "input.zip"
                with zipfile.ZipFile(archive, "w") as target:
                    target.writestr(name, b"data")
                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    package.extract(archive, root / "output")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "input.zip"
            with zipfile.ZipFile(archive, "w") as target:
                target.writestr("EXT/a.dll", b"one")
                target.writestr("ext/./a.dll", b"two")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                package.extract(archive, root / "output")

    def test_archive_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "input.zip"
            with zipfile.ZipFile(archive, "w") as target:
                member = zipfile.ZipInfo("link")
                member.create_system = 3
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
                target.writestr(member, "../outside")
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                package.extract(archive, root / "output")

    def test_wrong_pe_architecture_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "php.exe"
            executable.write_bytes(pe())
            package.verify_pe(executable)
            executable.write_bytes(pe(0x14C))
            with self.assertRaisesRegex(ValueError, "x64"):
                package.verify_pe(executable)

    def test_download_checksum_failure_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "input.zip"
            output.write_bytes(b"old")
            with patch.object(package.urllib.request, "urlopen", return_value=io.BytesIO(b"bad")):
                with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                    package.download("https://example.invalid/input.zip", "a" * 64, output)
            self.assertEqual(output.read_bytes(), b"old")
            self.assertFalse(output.with_suffix(".zip.partial").exists())


class PackagingTests(unittest.TestCase):
    def prepare(self, root):
        config = root / "scripts"
        config.mkdir()
        trust = b"test trust data"
        profile = {
            "extensions": ["mbstring"], "required_modules": ["Core", "mbstring"],
            "ca": {"url": "https://example.invalid/ca", "sha256": hashlib.sha256(trust).hexdigest()},
            "ca_license": {"url": "https://example.invalid/license", "sha256": hashlib.sha256(trust).hexdigest()},
        }
        (config / "profile.json").write_text(json.dumps(profile))
        (config / "README.md").write_text("Runtime documentation\n")
        archive = root / "input.zip"
        with zipfile.ZipFile(archive, "w") as target:
            for name in ("php.exe", "php-cgi.exe", "php8.dll", "ext/php_mbstring.dll"):
                target.writestr(name, pe())
            for name in ("license.txt", "readme-redist-bins.txt", "snapshot.txt"):
                target.writestr(name, "Official redistribution notice\n")
        release = {"version": "8.5.12", "sha256": package.digest(archive)}
        runtime = root / "Windows"
        with patch.object(package, "SCRIPTS", config), patch.object(
            package.urllib.request, "urlopen", side_effect=lambda *args, **kwargs: io.BytesIO(trust)
        ):
            package.prepare(release, archive, runtime)
        return runtime, release, archive

    def report(self, root, runtime):
        records = [
            {"path": path.relative_to(runtime).as_posix(), "status": "NotSigned",
             "sha256": package.digest(path), "signer_thumbprint": None}
            for path in runtime.rglob("*") if path.suffix in (".exe", ".dll")
        ]
        path = root / "signatures.json"
        path.write_text(json.dumps(records))
        return path

    def test_payload_config_and_final_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime, release, upstream = self.prepare(root)
            with zipfile.ZipFile(upstream) as source:
                for name in source.namelist():
                    self.assertEqual((runtime / name).read_bytes(), source.read(name))
            ini = (runtime / "php.ini").read_text()
            self.assertIn('extension_dir = "${_4D_PHP_RUNTIME}/ext"', ini)
            self.assertIn(";auto_prepend_file =", ini)
            self.assertIn("extension=mbstring", ini)
            self.assertNotIn(str(root), ini)
            result = package.archive_runtime(runtime, root / "distribution", self.report(root, runtime))
            with zipfile.ZipFile(result) as archive:
                self.assertIn("Windows/authenticode.json", archive.namelist())
                self.assertIn("Windows/ext/php_mbstring.dll", archive.namelist())
                manifest = json.loads(archive.read("Windows/runtime-manifest.json"))
                self.assertEqual(manifest["release"], release)
                self.assertFalse(manifest["thread_safe"])
            self.assertIn(package.digest(result), (result.parent / "SHA256SUMS").read_text())

    def test_existing_output_and_wrong_archive_hash_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime, release, archive = self.prepare(root)
            with self.assertRaisesRegex(ValueError, "never overlay"):
                package.prepare(release, archive, runtime)
            with self.assertRaisesRegex(ValueError, "ZIP checksum"):
                package.prepare({**release, "sha256": "0" * 64}, archive, root / "new")

    def test_modified_payload_is_not_packaged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime, _, _ = self.prepare(root)
            report = self.report(root, runtime)
            (runtime / "php.exe").write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "changed after preparation"):
                package.archive_runtime(runtime, root / "distribution", report)

    def test_invalid_incomplete_or_stale_signature_reports_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime, _, _ = self.prepare(root)
            report = self.report(root, runtime)
            original = json.loads(report.read_text())
            for records in (
                original[:-1],
                [{**original[0], "status": "HashMismatch"}] + original[1:],
                [{**original[0], "sha256": "0" * 64}] + original[1:],
            ):
                report.write_text(json.dumps(records))
                with self.assertRaises(ValueError):
                    package.verify_signatures(runtime, report)


class ManifestTests(unittest.TestCase):
    def test_remanifest_tracks_content_but_not_file_set_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "Windows"
            (runtime / "ext").mkdir(parents=True)
            payload = pe()
            (runtime / "php.exe").write_bytes(payload)
            (runtime / "ext/php_mbstring.dll").write_bytes(payload)
            manifest = {"release": {"version": "8.5.12"}, "files": {}}
            manifest["files"] = package.inventory(runtime)
            (runtime / "runtime-manifest.json").write_text(json.dumps(manifest))
            (runtime / "php.exe").write_bytes(pe() + b"rebuilt")
            package.remanifest(runtime)
            updated = json.loads((runtime / "runtime-manifest.json").read_text())
            self.assertNotEqual(
                updated["files"]["php.exe"], manifest["files"]["php.exe"]
            )
            (runtime / "extras").mkdir()
            (runtime / "extras/legacy.dll").write_bytes(pe())
            with self.assertRaisesRegex(ValueError, "file set changed"):
                package.remanifest(runtime)


class SigningTests(unittest.TestCase):
    FILES = ("glib-2.dll", "ext/php_mbstring.dll", "php.exe")

    def list_file(self, root, names=FILES):
        path = root / "signing-files.txt"
        path.write_text("\n".join(names) + "\n")
        return path

    def runtime(self, root, payload=None, extra=()):
        runtime = root / "Windows"
        (runtime / "ext").mkdir(parents=True, exist_ok=True)
        for name in self.FILES:
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            (runtime / name).write_bytes(payload or pe())
        for name in extra:
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            (runtime / name).write_bytes(pe())
        return runtime

    def signed_artifact(self, root, runtime, evidence=None, patch=None):
        signed = root / "signed"
        for name in self.FILES:
            original = runtime / name
            (signed / "original").joinpath(name).parent.mkdir(parents=True, exist_ok=True)
            (signed / "original" / name).write_bytes(original.read_bytes())
            (signed / "signed" / name).parent.mkdir(parents=True, exist_ok=True)
            (signed / "signed" / name).write_bytes(original.read_bytes() + b"signature")
        evidence = evidence or self.evidence(runtime)
        (signed / "evidence.json").write_text(json.dumps(evidence))
        return signed

    def signature(self):
        return {
            "valid": True, "timestamped": True, "subject": signing.EXPECTED_SUBJECT,
            "profile_eku": signing.EXPECTED_PROFILE_EKU,
            "signer_root_sha256": next(iter(signing.SIGNER_ROOT_SHA256)),
            "timestamp_root_sha256": next(iter(signing.TIMESTAMP_ROOT_SHA256)),
        }

    def evidence(self, runtime, source=None):
        return {
            "schema_version": 1,
            "source": source or {
                "repository": "miyako/php", "repository_id": "845880907",
                "owner_id": "1725068",
                "workflow_ref": "miyako/php/.github/workflows/package-php-windows.yml@refs/heads/main",
                "service_workflow_ref": "miyako/4d-windows-signing/.github/workflows/sign-windows.yml@" + "b" * 40,
                "ref": "refs/heads/main", "event": "workflow_dispatch",
                "commit": "c" * 40, "run_id": "123", "run_attempt": "1",
                "artifact_id": "456", "artifact_sha256": "d" * 64,
                "policy_ref": signing.POLICY_REF, "policy_sha": "e" * 40,
            },
            "files": [
                {"path": name,
                 "original_sha256": hashlib.sha256((runtime / name).read_bytes()).hexdigest()}
                for name in self.FILES
            ],
        }

    def environment(self):
        return {
            "GITHUB_REPOSITORY": "miyako/php",
            "GITHUB_REPOSITORY_ID": "845880907",
            "GITHUB_REPOSITORY_OWNER_ID": "1725068",
            "GITHUB_WORKFLOW_REF": "miyako/php/.github/workflows/package-php-windows.yml@refs/heads/main",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_SHA": "c" * 40,
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "1",
        }

    def test_stage_reconciles_and_copies_exact_pe_set(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = self.runtime(root)
            output = root / "unsigned"
            count = signing.stage(runtime, self.list_file(root), output)
            self.assertEqual(count, len(self.FILES))
            staged = sorted(
                path.relative_to(output).as_posix()
                for path in output.rglob("*") if path.is_file()
            )
            self.assertEqual(staged, sorted(self.FILES))
            with self.assertRaisesRegex(signing.SigningError, "never overlay"):
                signing.stage(runtime, self.list_file(root), output)

    def test_stage_rejects_runtime_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = self.runtime(root, extra=("icudt99.dll",))
            with self.assertRaisesRegex(signing.SigningError, "not approved for signing"):
                signing.stage(runtime, self.list_file(root), root / "unsigned")
            runtime = self.runtime(root)
            (runtime / "ext/php_mbstring.dll").unlink()
            with self.assertRaisesRegex(signing.SigningError, "Missing from runtime"):
                signing.stage(runtime, self.list_file(root), root / "unsigned")

    def test_stage_rejects_unsafe_or_colliding_lists(self):
        cases = (
            (("../php.exe",), "Unsafe"),
            (("ext/a.dll", "EXT/a.dll"), "collision"),
            (("php.ini",), "only contain PEs"),
            ((tuple(f"e{i:02d}.dll" for i in range(65))), "limit"),
            (("1.dll", "1.dll"), "Duplicate"),
            ((), "empty"),
        )
        for names, pattern in cases:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                runtime = self.runtime(root)
                with self.subTest(names=list(names)[:2]):
                    path = self.list_file(root, tuple(names))
                    with self.assertRaisesRegex(signing.SigningError, pattern):
                        signing.stage(runtime, path, root / "unsigned")

    def fixture(self, root):
        runtime = self.runtime(root)
        evidence = self.evidence(runtime)
        for item in evidence["files"]:
            item["signed_sha256"] = hashlib.sha256(
                (runtime / item["path"]).read_bytes() + b"signature"
            ).hexdigest()
            item["signature"] = self.signature()
        signed = self.signed_artifact(root, runtime, evidence)
        return runtime, signed, evidence, evidence["source"]

    def test_restore_applies_signed_files_and_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime, signed, evidence, good = self.fixture(root)
            restored = signing.verify_and_restore(
                runtime, signed, self.list_file(root), good,
                root / "signing-evidence.json",
            )
            self.assertEqual(restored, len(self.FILES))
            for name in self.FILES:
                self.assertEqual(
                    (runtime / name).read_bytes(),
                    (signed / "signed" / name).read_bytes(),
                )
            self.assertEqual(
                (root / "signing-evidence.json").read_text(),
                json.dumps(evidence),
            )

    def test_restore_rejects_binding_layout_and_payload_mismatches(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, signed, _, good = self.fixture(root)
            for source, pattern in (
                ({**good, "commit": "f" * 40}, "commit mismatch"),
                ({**good, "event": "push"}, "event mismatch"),
                ({**good, "policy_ref": "elsewhere@refs/heads/main"}, "policy"),
                ({**good, "policy_sha": "nothex"}, "policy"),
            ):
                with self.subTest(binding=source.get("policy_sha", "commit")):
                    with self.assertRaisesRegex(signing.SigningError, pattern):
                        signing.verify_and_restore(
                            self.runtime(root), signed, self.list_file(root), source
                        )
            (signed / "README.txt").write_text("stray")
            with self.assertRaisesRegex(signing.SigningError, "layout"):
                signing.verify_and_restore(
                    self.runtime(root), signed, self.list_file(root), good
                )
            (signed / "README.txt").unlink()

            def unaltered(evidence, signed):
                relative = evidence["files"][2]["path"]
                (signed / "signed" / relative).write_bytes(
                    (signed / "original" / relative).read_bytes()
                )
                evidence["files"][2]["signed_sha256"] = (
                    evidence["files"][2]["original_sha256"]
                )

            for mutation, pattern in (
                (lambda e, s: e["files"][1]["signature"].__setitem__("valid", False),
                 "Signature or timestamp"),
                (lambda e, s: e["files"][1]["signature"].__setitem__(
                    "signer_root_sha256", "0" * 64), "Signature or timestamp"),
                (lambda e, s: e["files"][2].__setitem__("signed_sha256", "0" * 64),
                 "signed file"),
                (unaltered, "did not alter"),
            ):
                with self.subTest(pattern=pattern):
                    runtime, signed, evidence, good = self.fixture(root)
                    mutation(evidence, signed)
                    (signed / "evidence.json").write_text(json.dumps(evidence))
                    with self.assertRaisesRegex(signing.SigningError, pattern):
                        signing.verify_and_restore(
                            runtime, signed, self.list_file(root), good
                        )

            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                runtime, signed, evidence, good = self.fixture(root)
                (runtime / evidence["files"][2]["path"]).write_bytes(b"rebuilt")
                with self.assertRaisesRegex(
                    signing.SigningError, "differs from the signed original"
                ):
                    signing.verify_and_restore(
                        runtime, signed, self.list_file(root), good
                    )

    def test_run_binding_requires_pinned_service_ref_and_environment(self):
        with patch.dict(os.environ, self.environment()):
            binding = signing.run_binding(
                "miyako/4d-windows-signing/.github/workflows/sign-windows.yml@" + "b" * 40,
                "456", "sha256:" + "d" * 64,
            )
            self.assertEqual(binding["repository"], "miyako/php")
            self.assertEqual(binding["artifact_sha256"], "d" * 64)
            with self.assertRaisesRegex(signing.SigningError, "full commit SHA"):
                signing.run_binding("miyako/4d-windows-signing/.github/workflows/sign-windows.yml@main", "456", "d" * 64)
            with self.assertRaisesRegex(signing.SigningError, "SHA-256 digest"):
                signing.run_binding(
                    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml@" + "b" * 40,
                    "456", "digest",
                )
        env = self.environment()
        del env["GITHUB_SHA"]
        with patch.dict(os.environ, env):
            # patch.dict only updates entries; remove the real runner variable
            # so the required-variable check is actually exercised.
            os.environ.pop("GITHUB_SHA", None)
            with self.assertRaisesRegex(signing.SigningError, "GITHUB_SHA"):
                signing.run_binding(
                    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml@" + "b" * 40,
                    "456", "d" * 64,
                )


if __name__ == "__main__":
    unittest.main()
