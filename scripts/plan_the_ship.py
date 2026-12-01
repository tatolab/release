# Copyright (c) 2025 Tatolab LLC
# SPDX-License-Identifier: GPL-3.0-only
"""Decides whether ship.yml moves every pointer to one version, and records the pair it moved them to.

A version ships only as a pair: the Tatolab runtime and Tato Studio of the same X.Y.Z, both already
on get.tatolab.com under their versioned paths and on the app's GitHub release. A version older
than the pair release.json records is a stale request and ships nothing; the same version again
moves the pointers again, so a failed run is recovered by running it again.

Usage:
  plan_the_ship.py plan VERSION      checks the pair and writes the plan as step outputs
  plan_the_ship.py record VERSION APP_COMMIT STREAMLIB_COMMIT
                                     writes release.json for the pair just shipped

GITHUB_OUTPUT, when set, is where `plan` appends its outputs; GITHUB_TOKEN, when set, authenticates
the GitHub API read of the app's release.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

GET_TATOLAB_COM_URL = "https://get.tatolab.com"
STREAMLIB_REPOSITORY_URL = "https://github.com/tatolab/streamlib"
APP_REPOSITORY_URL = "https://github.com/tatolab/tatolab-app"
APP_RELEASES_API_URL = "https://api.github.com/repos/tatolab/tatolab-app/releases/tags"
RELEASE_RECORD_PATH = Path(__file__).resolve().parent.parent / "release.json"

# get.tatolab.com's Cloudflare front answers urllib's default user agent with 403.
USER_AGENT = "tatolab-release"

SEMVER_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class ShipRefused(Exception):
    """The pair is not ready to ship; the message says what is missing."""


def semver_parts(version):
    match = SEMVER_PATTERN.match(version)
    if match is None:
        raise ShipRefused(f"not an X.Y.Z version: {version!r}")
    return tuple(int(part) for part in match.groups())


def newest_recorded_version(release_record):
    return max((release_record["runtime_version"], release_record["app_version"]), key=semver_parts)


def is_stale(version, release_record):
    """True when `version` is older than the newest version either half of the record names."""
    return semver_parts(version) < semver_parts(newest_recorded_version(release_record))


def runtime_files_of(version):
    tarball = f"releases/{version}/tatolab-runtime-{version}-x86_64-linux.tar.gz"
    return [tarball, f"{tarball}.sha256"]


def app_files_of(version):
    return [
        f"app/releases/{version}/Tato-Studio-{version}-arm64.dmg",
        f"app/releases/{version}/Tato-Studio-{version}-arm64-mac.zip",
        f"app/releases/{version}/Tato-Studio-{version}-amd64.deb",
        f"app/releases/{version}/Tato-Studio-{version}-x86_64.AppImage",
        f"app/releases/{version}/latest-mac.yml",
        f"app/releases/{version}/latest-linux.yml",
    ]


def update_manifest_version(manifest_text):
    match = re.search(r"^version: *(\S+)$", manifest_text, re.MULTILINE)
    return None if match is None else match.group(1)


def missing_from(paths, is_served):
    return [path for path in paths if not is_served(f"{GET_TATOLAB_COM_URL}/{path}")]


def check_the_pair(version, *, is_served, read_text, app_release_assets):
    """Raises ShipRefused unless every file of both halves of `version` is published."""
    missing = missing_from(runtime_files_of(version) + app_files_of(version), is_served)
    if missing:
        raise ShipRefused(f"{version} is not on get.tatolab.com yet: {', '.join(missing)}")
    for manifest in ("latest-mac.yml", "latest-linux.yml"):
        manifest_version = update_manifest_version(read_text(f"{GET_TATOLAB_COM_URL}/app/releases/{version}/{manifest}"))
        if manifest_version != version:
            raise ShipRefused(f"app/releases/{version}/{manifest} names version {manifest_version}, not {version}")
    dmg = f"Tato-Studio-{version}-arm64.dmg"
    if dmg not in app_release_assets(version):
        raise ShipRefused(f"tatolab-app's v{version} GitHub release carries no {dmg}, which the cask points at")


def is_served_over_http(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"Cache-Control": "no-cache", "User-Agent": USER_AGENT})) as response:
            return response.status == 200
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def read_text_over_http(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Cache-Control": "no-cache", "User-Agent": USER_AGENT})) as response:
        return response.read().decode("utf-8")


def app_release_assets_on_github(version):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{APP_RELEASES_API_URL}/v{version}", headers=headers)) as response:
            return {asset["name"] for asset in json.load(response)["assets"]}
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return set()
        raise


def commit_of_tag(repository_url, tag):
    """The commit `tag` points at, peeled through an annotated tag."""
    listing = subprocess.run(
        ["git", "ls-remote", repository_url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    refs = dict(reversed(line.split("\t")) for line in listing.splitlines() if line)
    commit = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
    if commit is None:
        raise ShipRefused(f"{repository_url} has no tag {tag}")
    return commit


def write_outputs(outputs):
    lines = "".join(f"{name}={value}\n" for name, value in outputs.items())
    sys.stdout.write(lines)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output_file:
            output_file.write(lines)


def plan(version):
    semver_parts(version)
    release_record = json.loads(RELEASE_RECORD_PATH.read_text(encoding="utf-8"))
    if is_stale(version, release_record):
        print(f"::notice::{version} is older than {newest_recorded_version(release_record)}, which release.json records: nothing moves")
        write_outputs({"ships": "false", "version": version})
        return
    check_the_pair(
        version,
        is_served=is_served_over_http,
        read_text=read_text_over_http,
        app_release_assets=app_release_assets_on_github,
    )
    write_outputs(
        {
            "ships": "true",
            "version": version,
            "app_commit": commit_of_tag(APP_REPOSITORY_URL, f"v{version}"),
            "streamlib_commit": commit_of_tag(STREAMLIB_REPOSITORY_URL, f"v{version}"),
        }
    )


def record(version, app_commit, streamlib_commit):
    semver_parts(version)
    release_record = {
        "runtime_version": version,
        "app_version": version,
        "app_commit": app_commit,
        "streamlib_commit": streamlib_commit,
    }
    RELEASE_RECORD_PATH.write_text(f"{json.dumps(release_record, indent=2)}\n", encoding="utf-8")


def main(arguments):
    try:
        if len(arguments) == 2 and arguments[0] == "plan":
            plan(arguments[1])
        elif len(arguments) == 4 and arguments[0] == "record":
            record(*arguments[1:])
        else:
            sys.exit(__doc__)
    except ShipRefused as refusal:
        print(f"::error::{refusal}")
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
