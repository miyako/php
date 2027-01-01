#!/usr/bin/env python3
"""Validate PHP's authoritative plist and generated Contents component layout."""
import argparse
import json
from pathlib import Path
import plistlib
import re
import sys

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), f"required regular file: {path}")
    return path


def read_plist(path):
    with regular(path).open("rb") as stream:
        value = plistlib.load(stream)
    require(isinstance(value, dict), f"invalid plist object: {path}")
    return value


def validate_metadata(root):
    root = Path(root).resolve()
    info = read_plist(root / "Info.plist")
    version = info.get("CFBundleShortVersionString")
    require(isinstance(version, str) and SEMVER.fullmatch(version),
            "Info.plist CFBundleShortVersionString must be stable X.Y.Z")
    require(info.get("CFBundleVersion") == version,
            "Info.plist bundle versions must match")
    package = json.loads(regular(root / "package.json").read_text(encoding="utf-8"))
    require(isinstance(package, dict) and package.get("version") == version,
            "package.json version must match Info.plist")
    template_path = root / "template.json"
    if template_path.exists():
        template = json.loads(regular(template_path).read_text(encoding="utf-8"))
        require(isinstance(template, dict) and template.get("version") == version,
                "template.json version must match Info.plist")
    return version


def validate_layout(root, product):
    root = Path(root).resolve()
    product = Path(product)
    require(product.is_dir() and not product.is_symlink(), "built component must be a real directory")
    product = product.resolve()
    contents = product / "Contents"
    require(contents.is_dir() and not contents.is_symlink(), "Contents directory is required")
    require([path for path in product.iterdir() if path.name != "Contents"] == [],
            "legacy payload remains outside Contents")
    source = regular(root / "Info.plist")
    packed = regular(contents / "Info.plist")
    require(source.read_bytes() == packed.read_bytes(),
            "Contents/Info.plist differs from the authoritative plist")
    archives = [path for path in contents.iterdir() if path.suffix.lower() == ".4dz"]
    require(len(archives) == 1 and regular(archives[0]),
            "Contents must contain exactly one compiled .4DZ")
    require(not any(product.glob("*.4DZ")), "compiled .4DZ must be inside Contents")
    return archives[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    metadata = commands.add_parser("metadata")
    metadata.add_argument("--root", type=Path, default=Path.cwd())
    layout = commands.add_parser("layout")
    layout.add_argument("--root", type=Path, default=Path.cwd())
    layout.add_argument("--product", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "metadata":
            print(validate_metadata(args.root))
        else:
            print(validate_layout(args.root, args.product))
    except (ValueError, OSError, KeyError, TypeError, plistlib.InvalidFileException) as error:
        print(f"component layout validation failed: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
