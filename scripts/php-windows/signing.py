#!/usr/bin/env python3
"""Stage the runtime PE set for central Windows signing and restore signed files.

The reusable workflow miyako/4d-windows-signing/.github/workflows/sign-windows.yml
signs exactly the file set allowlisted for this repository in that service's
policy/signing-policy.json.  The uploaded unsigned artifact must contain those
files — and nothing else — at the same relative paths.  `stage` reconciles the
prepared runtime against scripts/php-windows/signing-files.txt (which mirrors
the policy entry) and copies the approved files into the artifact directory.
`restore` verifies the signed artifact's evidence against this very workflow
run, rebuilds the runtime tree from the signed files, and keeps the evidence
for distribution.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys


# Mirrors policy/signing-policy.json in miyako/4d-windows-signing.
SERVICE_REPOSITORY = "miyako/4d-windows-signing"
POLICY_REF = f"{SERVICE_REPOSITORY}@refs/heads/main"
SERVICE_WORKFLOW_PREFIX = f"{SERVICE_REPOSITORY}/.github/workflows/"
EXPECTED_SUBJECT = (
    "CN=株式会社フォーディー・ジャパン, O=株式会社フォーディー・ジャパン, "
    "L=渋谷区, S=Tokyo-to, C=JP"
)
EXPECTED_PROFILE_EKU = "1.3.6.1.4.1.311.97.463203905.194164305.189419576.777365369"
SIGNER_ROOT_SHA256 = {
    "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270",
}
TIMESTAMP_ROOT_SHA256 = {
    "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270",
}
MAX_FILES = 64  # policy limits.file_count

SHA256 = re.compile(r"[0-9a-f]{64}")
POLICY_SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"(?:sha256:)?([0-9a-fA-F]{64})")
PE_SUFFIXES = (".exe", ".dll")


class SigningError(ValueError):
    pass


def normalize_digest(value):
    match = DIGEST.fullmatch(str(value or "").strip())
    if not match:
        raise SigningError("Artifact digest must be a SHA-256 digest")
    return match.group(1).lower()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def safe_relative_path(name):
    """Reject anything that is not a plain relative POSIX-style path."""
    if not name or name != name.strip() or "\\" in name:
        return None
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or not path.parts
        or any(part in ("", ".", "..") for part in path.parts)
        or any(":" in part or part != part.strip() or part.endswith(".")
               for part in path.parts)
    ):
        return None
    return name


def load_file_list(list_path):
    expected = []
    seen = set()
    folded = set()
    for line in list_path.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        if name != safe_relative_path(name):
            raise SigningError(f"Unsafe path in signing file list: {name}")
        if name in seen:
            raise SigningError(f"Duplicate path in signing file list: {name}")
        if name.casefold() in folded:
            raise SigningError(f"Case-insensitive path collision: {name}")
        if not name.casefold().endswith(PE_SUFFIXES):
            raise SigningError(f"Signing file list must only contain PEs: {name}")
        seen.add(name)
        folded.add(name.casefold())
        expected.append(name)
    if not expected:
        raise SigningError("Signing file list is empty")
    if len(expected) > MAX_FILES:
        raise SigningError(
            f"Signing file list exceeds the central service limit of {MAX_FILES} files"
        )
    return expected


def runtime_pe_paths(runtime_root):
    return sorted(
        path.relative_to(runtime_root).as_posix()
        for path in runtime_root.rglob("*")
        if path.is_file() and path.suffix.lower() in PE_SUFFIXES
    )


def reconcile(runtime_root, expected):
    actual = runtime_pe_paths(runtime_root)
    missing = sorted(set(expected) - set(actual))
    unapproved = sorted(set(actual) - set(expected))
    if missing or unapproved:
        raise SigningError(
            "Runtime PE set does not match the central signing policy in "
            "miyako/4d-windows-signing (scripts/php-windows/signing-files.txt). "
            "Update that policy entry and signing-files.txt for the new official "
            "distribution. Missing from runtime: "
            f"{missing or '[]'}; not approved for signing: {unapproved or '[]'}"
        )


def stage(runtime_root, list_path, output_dir):
    expected = load_file_list(list_path)
    if not runtime_root.is_dir():
        raise SigningError(f"Runtime directory is missing: {runtime_root}")
    reconcile(runtime_root, expected)
    if output_dir.exists():
        raise SigningError(
            f"Use a fresh unsigned staging directory, never overlay an older one: {output_dir}"
        )
    for relative in expected:
        source = runtime_root.joinpath(*PurePosixPath(relative).parts)
        target = output_dir.joinpath(*PurePosixPath(relative).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return len(expected)


def run_binding(service_workflow_ref, artifact_id, artifact_digest):
    workflow = service_workflow_ref.strip()
    if not workflow.startswith(SERVICE_WORKFLOW_PREFIX) or not re.fullmatch(
        r"miyako/4d-windows-signing/.github/workflows/sign-windows\.yml@[0-9a-f]{40}",
        workflow,
    ):
        raise SigningError(
            "The central service workflow reference must be pinned by full commit SHA"
        )
    required = (
        "GITHUB_REPOSITORY",
        "GITHUB_REPOSITORY_ID",
        "GITHUB_REPOSITORY_OWNER_ID",
        "GITHUB_WORKFLOW_REF",
        "GITHUB_REF",
        "GITHUB_EVENT_NAME",
        "GITHUB_SHA",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_ATTEMPT",
    )
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise SigningError(
            "GitHub Actions environment is missing: " + ", ".join(missing)
        )
    return {
        "repository": os.environ["GITHUB_REPOSITORY"],
        "repository_id": os.environ["GITHUB_REPOSITORY_ID"],
        "owner_id": os.environ["GITHUB_REPOSITORY_OWNER_ID"],
        "workflow_ref": os.environ["GITHUB_WORKFLOW_REF"],
        "service_workflow_ref": workflow,
        "ref": os.environ["GITHUB_REF"],
        "event": os.environ["GITHUB_EVENT_NAME"],
        "commit": os.environ["GITHUB_SHA"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "artifact_id": artifact_id.strip(),
        "artifact_sha256": normalize_digest(artifact_digest),
    }


def expected_layout(root, expected):
    allowed = {(root / "evidence.json").relative_to(root).as_posix()}
    for relative in expected:
        for section in ("original", "signed"):
            allowed.add(
                (root / section).joinpath(*PurePosixPath(relative).parts)
                .relative_to(root).as_posix()
            )
    return allowed


def verify_signature_record(item):
    signature = item.get("signature") or {}
    if (
        signature.get("valid") is not True
        or signature.get("timestamped") is not True
        or signature.get("subject") != EXPECTED_SUBJECT
        or signature.get("profile_eku") != EXPECTED_PROFILE_EKU
        or str(signature.get("signer_root_sha256", "")).lower() not in SIGNER_ROOT_SHA256
        or str(signature.get("timestamp_root_sha256", "")).lower()
        not in TIMESTAMP_ROOT_SHA256
    ):
        raise SigningError(
            f"Signature or timestamp validation failed for {item.get('path')}"
        )


def verify_and_restore(runtime_root, signed_dir, list_path, binding,
                       evidence_output=None):
    expected = load_file_list(list_path)
    root = Path(signed_dir)
    if not root.is_dir():
        raise SigningError(f"Signed artifact directory is missing: {root}")
    actual = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*") if path.is_file()
    }
    if actual != expected_layout(root, expected):
        raise SigningError(
            "Signed artifact layout is unexpected: " + ", ".join(sorted(actual))
        )
    evidence = json.loads((root / "evidence.json").read_text(encoding="utf-8"))
    if evidence.get("schema_version") != 1:
        raise SigningError("Signing evidence schema is unsupported")
    source = evidence.get("source") or {}
    for key, value in binding.items():
        if str(source.get(key, "")) != str(value):
            raise SigningError(
                f"Evidence does not bind this run: {key} mismatch"
            )
    if source.get("policy_ref") != POLICY_REF or not POLICY_SHA.fullmatch(
        str(source.get("policy_sha", ""))
    ):
        raise SigningError("Evidence does not pin the central policy revision")
    files = evidence.get("files")
    if not isinstance(files, list) or not files:
        raise SigningError("Evidence contains no files")
    paths = [item.get("path") if isinstance(item, dict) else None for item in files]
    if len(paths) != len(set(paths)) or set(paths) != set(expected):
        raise SigningError("Evidence does not cover exactly the approved file set")
    for item in files:
        relative = item["path"]
        parts = PurePosixPath(relative).parts
        original = root.joinpath("original", *parts)
        signed = root.joinpath("signed", *parts)
        target = runtime_root.joinpath(*parts)
        original_hash = digest(original)
        signed_hash = digest(signed)
        if item.get("original_sha256") != original_hash:
            raise SigningError(
                f"Evidence does not bind the prepared runtime file: {relative}"
            )
        if digest(target) != original_hash:
            raise SigningError(
                f"Rebuilt runtime file differs from the signed original: {relative}"
            )
        verify_signature_record(item)
        if item.get("signed_sha256") != signed_hash:
            raise SigningError(f"Evidence does not bind the signed file: {relative}")
        if signed_hash == original_hash:
            raise SigningError(f"Signing did not alter the expected file: {relative}")
        shutil.copyfile(signed, target)
    if evidence_output:
        destination = Path(evidence_output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "evidence.json", destination)
    return len(files)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage")
    staging.add_argument("runtime", type=Path)
    staging.add_argument("files", type=Path)
    staging.add_argument("output", type=Path)
    restoring = commands.add_parser("restore")
    restoring.add_argument("runtime", type=Path)
    restoring.add_argument("signed", type=Path)
    restoring.add_argument("files", type=Path)
    restoring.add_argument("--service-workflow-ref", required=True)
    restoring.add_argument("--artifact-id", required=True)
    restoring.add_argument("--artifact-digest", required=True)
    restoring.add_argument("--evidence-output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "stage":
            count = stage(args.runtime, args.files, args.output)
            print(f"Staged {count} executables for central signing")
        else:
            binding = run_binding(
                args.service_workflow_ref, args.artifact_id, args.artifact_digest
            )
            count = verify_and_restore(
                args.runtime, args.signed, args.files, binding, args.evidence_output
            )
            print(f"Restored {count} centrally signed executables")
    except (SigningError, KeyError, json.JSONDecodeError, OSError) as exc:
        print(f"Windows signing intake failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
