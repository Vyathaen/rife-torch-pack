#!/usr/bin/env python3
"""Hold the pack store to the two rules that keep its downloads working.

This repository is not the language-pack one. Here **the bytes are release
assets**, not files in git: the README says the tree is documentation only, and
the two compute archives are 1.6-1.9 GB, which no commit should ever carry. So
there are two separate invariants, and this checks both:

    python check-manifests.py                  # the tree: documentation only
    python check-manifests.py --release TAG    # the release: manifests match assets

**Tree mode** refuses a commit that adds an archive, a model, or a manifest. A
manifest committed here would be a second copy of the release's, which nothing
regenerates - the exact drift this gate exists to prevent, frozen into history.

**Release mode** compares each `*.manifest.json` asset with the archive it names,
using the digest and size GitHub reports for the asset. No 2 GB download: GitHub
stores a sha256 per uploaded asset, so the manifest's claim is checked against
what the service actually holds. A re-uploaded archive under the same name - the
real way this store drifts - fails here.

The player compiles the size and SHA-256 of each pack it fetches into
`ComputePackService`, so a mismatch also shows up as `the download did not match
its published SHA-256`. This catches the store's side of it before a user does.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

REPO = "Vyathaen/rife-torch-pack"

# Anything that is bytes rather than prose: the store's rule is that these live in
# the release, because a 1.6 GB asset in git is both unrunnable and permanent.
BINARY_SUFFIXES = (".zip", ".bin", ".pkl", ".onnx", ".pt", ".gguf", ".manifest.json")

MAX_TREE_BYTES = 5 * 1024 * 1024


# --------------------------------------------------------------------- tree mode
def check_tree(root: Path) -> int:
    found: list[str] = []

    for path in sorted(root.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        name = path.name.lower()
        if name.endswith(BINARY_SUFFIXES):
            found.append(f"{path.relative_to(root)}: a pack or a manifest belongs in the "
                         f"release, not in the tree")
        elif path.stat().st_size > MAX_TREE_BYTES:
            found.append(f"{path.relative_to(root)}: {path.stat().st_size:,} B is larger "
                         f"than any document here has reason to be")

    if found:
        for problem in found:
            print(f"FAIL {problem}", file=sys.stderr)
        print(file=sys.stderr)
        print("The git tree is documentation only; upload packs and manifests to a "
              "release.", file=sys.stderr)
        return 1

    print("ok: the tree carries no packs and no manifests")
    return 0


# ------------------------------------------------------------------ release mode
def fetch_release(tag: str) -> dict:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    url = (f"https://api.github.com/repos/{REPO}/releases/tags/{tag}"
           if tag != "latest" else f"https://api.github.com/repos/{REPO}/releases/latest")
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "savitar-pack-check",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def check_release(tag: str) -> int:
    try:
        release = fetch_release(tag)
    except Exception as error:  # noqa: BLE001 - any failure here means "cannot verify"
        print(f"FAIL could not read the release {tag}: {error}", file=sys.stderr)
        return 1

    release_tag = release.get("tag_name", tag)
    assets = {asset["name"]: asset for asset in release.get("assets", [])}
    found: list[str] = []
    checked = 0

    manifests = [name for name in assets if name.endswith(".manifest.json")]
    if not manifests:
        found.append(f"release {release_tag} carries no *.manifest.json")

    for manifest_name in sorted(manifests):
        asset = assets[manifest_name]
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(asset["browser_download_url"],
                                           headers={"User-Agent": "savitar-pack-check"}),
                    timeout=30) as response:
                manifest = json.load(response)
        except Exception as error:  # noqa: BLE001
            found.append(f"{manifest_name}: unreadable ({error})")
            continue

        archive_name = str(manifest.get("asset", ""))
        if not archive_name:
            found.append(f"{manifest_name}: no 'asset' key naming the archive it describes")
            continue
        if not archive_name.endswith(".zip") or \
                manifest_name != archive_name[:-len(".zip")] + ".manifest.json":
            found.append(f"{manifest_name}: names '{archive_name}', so a downloader "
                         f"cannot pair the two by name")
        if archive_name not in assets:
            found.append(f"{manifest_name}: names '{archive_name}', which is not in "
                         f"release {release_tag}")
            continue

        archive = assets[archive_name]
        digest = str(archive.get("digest") or "")
        if not digest.startswith("sha256:"):
            found.append(f"{archive_name}: GitHub reports no sha256 digest for it, so the "
                         f"manifest cannot be checked")
            continue

        claimed_hash = str(manifest.get("zip_sha256", "")).lower()
        actual_hash = digest.split(":", 1)[1].lower()
        claimed_size = manifest.get("zip_bytes")

        if claimed_hash != actual_hash:
            found.append(f"{manifest_name}: claims sha256 {claimed_hash or '(missing)'}, "
                         f"the asset is {actual_hash} - the archive was replaced without "
                         f"regenerating the manifest")
        if claimed_size != archive.get("size"):
            found.append(f"{manifest_name}: claims {claimed_size} bytes, the asset is "
                         f"{archive.get('size')} bytes")
        checked += 1

    # Every compute pack ships a manifest beside it; the subtitles pack is a single
    # archive with no companion, which is why this is not "every asset".
    for name in sorted(assets):
        if name.startswith("compute-pack-") and name.endswith(".zip"):
            if f"{name[:-len('.zip')]}.manifest.json" not in assets:
                found.append(f"{name}: no manifest beside it")

    if found:
        for problem in found:
            print(f"FAIL {problem}", file=sys.stderr)
        print(file=sys.stderr)
        print("Regenerate with bench/pack-compute.py and upload the manifest with the "
              "archive, in the same release.", file=sys.stderr)
        return 1

    print(f"ok: {checked} manifest(s) match their assets in {release_tag}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release", metavar="TAG", default=None,
                        help="check a release's manifests against its assets "
                             "(TAG or 'latest'); default is the tree")
    parser.add_argument("--tree", default=".", help="root of the tree to check")
    args = parser.parse_args()

    if args.release:
        return check_release(args.release)
    return check_tree(Path(args.tree).resolve())


if __name__ == "__main__":
    raise SystemExit(main())
