"""Explicit release layouts and independently retained acceptance manifests."""
import json
from pathlib import Path
import re
import subprocess

from verify_release_artifact import sha256_file

LAYOUTS = json.loads(Path(__file__).with_name("release_layouts.json").read_text())
REPO = "drakahari/DLMS_next"

# One reviewed packaging-only child for the exact stable Mac Original product.
MAC_ORIGINAL_334 = ("v3.3.4", "DLMS-3.3.4-macos-arm64.zip")
MAC_ORIGINAL_334_APPLICATION = "c90e68478f6b203c517fca70855267bcfef884fd"
MAC_ORIGINAL_334_PACKAGING = "b5370e19389f1776e3809c4388dd03a185a63030"


def mac_original_334_packaging(source_root, commit):
    if commit != MAC_ORIGINAL_334_APPLICATION:
        raise ValueError("Mac Original 3.3.4 application/tag commit mismatch")
    child = subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(source_root), "cat-file",
         "commit", MAC_ORIGINAL_334_PACKAGING],
        stderr=subprocess.PIPE,
    )
    # Use the raw commit headers, so grafts, shallow history and replace refs
    # cannot make a different parent relationship appear to pass the check.
    parents = [line.removeprefix(b"parent ") for line in child.split(b"\n\n", 1)[0].splitlines()
               if line.startswith(b"parent ")]
    if parents != [commit.encode("ascii")]:
        raise ValueError("Mac Original 3.3.4 packaging commit must have the application as its sole parent")
    return MAC_ORIGINAL_334_PACKAGING


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate release field: {key}")
        result[key] = value
    return result


def acceptance_plan(args, commit, source):
    """Check identity before any downloads. The manifest is a trusted local input."""
    layout = LAYOUTS.get(args.tag)
    path = getattr(args, "manifest", None)
    if not layout:
        # Only the historical checksum-only Original workflow predates these maps.
        if (path or not re.fullmatch(r"v\d+\.\d+\.\d+", args.tag)
                or tuple(map(int, args.tag[1:].split("."))) > (3, 3, 0)):
            raise ValueError("Unmapped release tag")
        return None
    if not path:
        raise ValueError("A trusted --manifest is required for this release")
    plan = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    row = layout["assets"].get(args.asset)
    if not row or not isinstance(plan, dict):
        raise ValueError("Unknown release asset or invalid manifest")
    expected = dict(repository=REPO, tag=args.tag, tag_commit=commit, asset=args.asset,
                    version=layout["version"], edition=layout["edition"], **row)
    raw_mac_original = (args.tag, args.asset) == MAC_ORIGINAL_334
    if "tag_commit" in layout:
        if commit != layout["tag_commit"]:
            raise ValueError("Historical tag commit mismatch")
        expected["application_commit"] = layout["application_commit"]
    elif raw_mac_original:
        expected["application_commit"] = commit
        expected["packaging_commit"] = mac_original_334_packaging(args.source_root, commit)
    else:
        expected["packaging_commit"] = commit
        # Only the Windows Desktop tag is placed on a packaging child.
        # Its direct parent must match the application revision in the receipt.
        if args.tag not in ("desktop-v3.3.2-windows", "desktop-v3.3.3-windows", "desktop-v3.3.4-windows"):
            expected["application_commit"] = commit
        else:
            expected["application_commit"] = subprocess.check_output(
                ["git", "-C", str(args.source_root), "rev-parse", commit + "^"], text=True).strip()
    if args.repo != REPO:
        raise ValueError("Release repository mismatch")
    for key, value in expected.items():
        if plan.get(key) != value:
            raise ValueError(f"Release identity mismatch: {key}")
    if not isinstance(plan.get("build_id"), str) or not plan["build_id"].strip():
        raise ValueError("Missing build identity")
    for key in ("application_commit", "packaging_commit"):
        revision = plan[key]
        if revision != commit:
            raw = ["--no-replace-objects"] if raw_mac_original else []
            app = subprocess.check_output(["git", *raw, "-C", str(args.source_root),
                                           "show", revision + ":app.py"], stderr=subprocess.PIPE)
            if app != (source / "app.py").read_bytes():
                raise ValueError(f"Application differs at {key}")
    if args.tag == "v3.3.2-rc1":
        readme = getattr(args, "package_readme", None)
        if not readme or sha256_file(readme) != plan.get("readme_sha256"):
            raise ValueError("Matching RC1 platform README overlay required")
        (source / "release_assets/README.txt").write_bytes(readme.read_bytes())
    files = [args.asset, "SHA256SUMS.txt", *layout["companions"]]
    if "notices" in row:
        files.append(row["notices"])
    hashes = plan.get("sha256")
    if not isinstance(hashes, dict) or set(hashes) != set(files):
        raise ValueError("Expected exact package, checksums, corresponding source and platform notices")
    if not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in hashes.values()):
        raise ValueError("Invalid SHA-256 in release manifest")
    return plan


def verify_materials(plan, output, fetch, entries):
    """Bind every required file to independent hashes and the release checksums."""
    for name, digest in plan["sha256"].items():
        if name != "SHA256SUMS.txt" and entries.get(name) != digest:
            raise ValueError(f"Missing or mismatched checksum for {name}")
        if name not in (plan["asset"], "SHA256SUMS.txt"):
            fetch(name)
        if sha256_file(output / name) != digest:
            raise ValueError(f"Independent SHA-256 mismatch for {name}")
    # RC1 retained a different map format. Require the stable schema here.
    if plan["version"] in ("3.3.2", "3.3.3", "3.3.4"):
        source_map = json.loads((output / "SOURCE_MAP.json").read_text(), object_pairs_hook=unique)
        if not isinstance(source_map, dict) or not isinstance(source_map.get("assets"), dict):
            raise ValueError("Invalid stable source map")
        row = source_map["assets"].get(plan["asset"])
        if not isinstance(row, dict) or any(row.get(k) != plan[k] for k in (
                "repository", "tag", "tag_commit", "edition", "version", "target",
                "application_commit", "packaging_commit", "build_id")):
            raise ValueError("Source map identity mismatch")
        bound = {k: v for k, v in plan["sha256"].items() if k not in ("SHA256SUMS.txt", "SOURCE_MAP.json")}
        if row.get("sha256") != bound:
            raise ValueError("Source map payload or recipient materials mismatch")
