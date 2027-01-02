# Copyright (c) 2025 Tatolab LLC
# SPDX-License-Identifier: GPL-3.0-only
"""Decides what ship.yml releases, whether a channel may move to a pair, and records both.

`release` decides whether a run releases at all. It takes streamlib at the newest commit
of main whose run of streamlib's ci.yml passed, and tatolab-app at its main. It releases
when either moved since the pair release.json records, or when the run was dispatched by hand, and
only when that streamlib commit contains the one last released, so no release goes back, and the one
the app's runtime client is pinned to, and serves that pinned commit's control contract version,
since the app's build refuses any other runtime.

`plan VERSION` decides whether the pointers may move: a version ships only as a pair, the Tatolab
runtime and Tato Studio of the same X.Y.Z, both already on get.tatolab.com under their versioned
paths and on the app's GitHub release. A version older than the pair release.json records is a
stale request and ships nothing; the same version again moves the pointers again, so a failed run
is recovered by running it again.

release.json records the pair the last release built (`last_release`), which `release` compares
both mains against, and the version each channel serves (`channels`): dev, nightly and stable.

Usage:
  plan_the_ship.py release [--by-hand | STREAMLIB_COMMIT]
                                     writes whether to release, and the two main commits, as outputs;
                                     STREAMLIB_COMMIT is one whose run passed all but the job that says so
  plan_the_ship.py version-is-free VERSION APP_COMMIT
                                     refuses a version Tato Studio already shipped from another commit
  plan_the_ship.py plan VERSION      checks a just-built pair, refusing one older than the last release
  plan_the_ship.py pair VERSION      checks any published pair, as a promotion does, and writes its commits
  plan_the_ship.py record VERSION APP_COMMIT STREAMLIB_COMMIT STREAMLIB_MAIN_COMMIT
                                     records the pair a release just built as the last release
  plan_the_ship.py record-channel CHANNEL VERSION
                                     records the version CHANNEL now serves
  plan_the_ship.py channel-version CHANNEL
                                     writes the version CHANNEL serves as the step output `version`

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
STREAMLIB_PASSED_RUNS_API_URL = (
    "https://api.github.com/repos/tatolab/streamlib/actions/workflows/ci.yml/runs?branch=main&event=push&status=success&per_page=1"
)
APP_REPOSITORY_URL = "https://github.com/tatolab/tatolab-app"
APP_RELEASES_API_URL = "https://api.github.com/repos/tatolab/tatolab-app/releases/tags"
STREAMLIB_RAW_FILES_URL = "https://raw.githubusercontent.com/tatolab/streamlib"
APP_RAW_FILES_URL = "https://raw.githubusercontent.com/tatolab/tatolab-app"
RUNTIME_CLIENT_PIN_PATH = "apps/tato-app/tatolab-runtime-client-pin.json"
CONTROL_CONTRACT_PATH = "sdk/tatolab-runtime-client/contract.json"
RELEASE_RECORD_PATH = Path(__file__).resolve().parent.parent / "release.json"

# get.tatolab.com's Cloudflare front answers urllib's default user agent with 403.
USER_AGENT = "tatolab-release"

SEMVER_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

CHANNELS = ("dev", "nightly", "stable")


class ShipRefused(Exception):
    """The pair is not ready to ship; the message says what is missing."""


def semver_parts(version):
    match = SEMVER_PATTERN.match(version)
    if match is None:
        raise ShipRefused(f"not an X.Y.Z version: {version!r}")
    return tuple(int(part) for part in match.groups())


def newest_recorded_version(release_record):
    return release_record["last_release"]["version"]


def read_the_release_record(text):
    """release.json as `last_release` and `channels`; a record from before channels names one pair every channel served."""
    record = json.loads(text)
    if "last_release" in record:
        return record
    version = max((record["runtime_version"], record["app_version"]), key=semver_parts)
    return {
        "last_release": {
            "version": version,
            "app_commit": record["app_commit"],
            "streamlib_commit": record["streamlib_commit"],
            "streamlib_main_commit": record.get("streamlib_main_commit", ""),
        },
        "channels": {channel: version for channel in CHANNELS},
    }


def check_the_channel(channel):
    if channel not in CHANNELS:
        raise ShipRefused(f"no channel named {channel!r}: the channels are {', '.join(CHANNELS)}")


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


def main_moved(release_record, streamlib_main_commit, app_main_commit):
    """True when either repository's main is not the commit release.json says was last released."""
    last_release = release_record["last_release"]
    return last_release.get("streamlib_main_commit") != streamlib_main_commit or last_release.get("app_commit") != app_main_commit


def why_the_runtime_cannot_carry_the_app(*, pin_is_contained, pinned_contract_version, main_contract_version):
    """None when streamlib's main can be released under the app, else the reason it cannot."""
    if not pin_is_contained:
        return "streamlib's main does not contain the streamlib commit the app's runtime client is pinned to"
    if pinned_contract_version != main_contract_version:
        return (
            f"streamlib's main serves control contract version {main_contract_version}, and the app's runtime client "
            f"is pinned to a commit serving version {pinned_contract_version}"
        )
    return None


def check_the_version_is_free(version, app_commit, *, app_tag_commit):
    """Raises ShipRefused when tatolab-app already released `version` from a commit other than `app_commit`.

    A run recovered by running it again finds its own tag and goes on; any other commit under the
    same version would overwrite files get.tatolab.com serves as immutable.
    """
    if app_tag_commit is not None and app_tag_commit != app_commit:
        raise ShipRefused(
            f"Tato Studio {version} already shipped from tatolab-app {app_tag_commit}; dispatch a release with a "
            f"version above it"
        )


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


def read_the_github_api(url):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as response:
        return json.load(response)


def newest_commit_of(passed_runs):
    if not passed_runs["workflow_runs"]:
        raise ShipRefused("no run of streamlib's ci.yml on main passed")
    return passed_runs["workflow_runs"][0]["head_sha"]


def app_release_assets_on_github(version):
    try:
        return {asset["name"] for asset in read_the_github_api(f"{APP_RELEASES_API_URL}/v{version}")["assets"]}
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return set()
        raise


def commit_of_tag_or_none(repository_url, tag):
    try:
        return commit_of_tag(repository_url, tag)
    except ShipRefused:
        return None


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


def commit_of_branch(repository_url, branch):
    listing = subprocess.run(
        ["git", "ls-remote", repository_url, f"refs/heads/{branch}"], check=True, capture_output=True, text=True
    ).stdout
    if not listing:
        raise ShipRefused(f"{repository_url} has no branch {branch}")
    return listing.split("\t")[0]


def contract_version_at(commit):
    contract = json.loads(read_text_over_http(f"{STREAMLIB_RAW_FILES_URL}/{commit}/{CONTROL_CONTRACT_PATH}"))
    return contract["info"]["x-contract-version"]


def streamlib_contains(ancestor, descendant):
    """True when streamlib's `descendant` has `ancestor` in its history."""
    directory = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "streamlib-ancestry"
    subprocess.run(["git", "init", "-q", str(directory)], check=True)
    subprocess.run(
        ["git", "-C", str(directory), "fetch", "-q", "--filter=tree:0", STREAMLIB_REPOSITORY_URL, descendant], check=True
    )
    return subprocess.run(["git", "-C", str(directory), "merge-base", "--is-ancestor", ancestor, "FETCH_HEAD"]).returncode == 0


def write_outputs(outputs):
    lines = "".join(f"{name}={value}\n" for name, value in outputs.items())
    sys.stdout.write(lines)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output_file:
            output_file.write(lines)


def plan(version):
    semver_parts(version)
    release_record = read_the_release_record(RELEASE_RECORD_PATH.read_text(encoding="utf-8"))
    if is_stale(version, release_record):
        print(f"::notice::{version} is older than {newest_recorded_version(release_record)}, which release.json records: nothing moves")
        write_outputs({"ships": "false", "version": version})
        return
    pair(version)


def pair(version):
    semver_parts(version)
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


def release(by_hand, streamlib_main_commit):
    release_record = read_the_release_record(RELEASE_RECORD_PATH.read_text(encoding="utf-8"))
    streamlib_main_commit = streamlib_main_commit or newest_commit_of(read_the_github_api(STREAMLIB_PASSED_RUNS_API_URL))
    app_main_commit = commit_of_branch(APP_REPOSITORY_URL, "main")
    outputs = {"streamlib_main_commit": streamlib_main_commit, "app_commit": app_main_commit}
    if not by_hand and not main_moved(release_record, streamlib_main_commit, app_main_commit):
        print("::notice::neither streamlib's nor tatolab-app's main moved since the last release: nothing to release")
        write_outputs({"releases": "false", **outputs})
        return
    last_released_commit = release_record["last_release"].get("streamlib_main_commit")
    if last_released_commit and not streamlib_contains(last_released_commit, streamlib_main_commit):
        print("::warning::the last release holds commits of streamlib's main that have not passed yet: nothing is released until they do")
        write_outputs({"releases": "false", **outputs})
        return
    pinned_commit = json.loads(read_text_over_http(f"{APP_RAW_FILES_URL}/{app_main_commit}/{RUNTIME_CLIENT_PIN_PATH}"))[
        "streamlib_commit"
    ]
    reason = why_the_runtime_cannot_carry_the_app(
        pin_is_contained=streamlib_contains(pinned_commit, streamlib_main_commit),
        pinned_contract_version=contract_version_at(pinned_commit),
        main_contract_version=contract_version_at(streamlib_main_commit),
    )
    if reason is not None:
        print(f"::warning::{reason}: nothing is released until they agree")
        write_outputs({"releases": "false", **outputs})
        return
    write_outputs({"releases": "true", **outputs})


def write_the_release_record(release_record):
    RELEASE_RECORD_PATH.write_text(f"{json.dumps(release_record, indent=2)}\n", encoding="utf-8")


def record(version, app_commit, streamlib_commit, streamlib_main_commit):
    semver_parts(version)
    release_record = read_the_release_record(RELEASE_RECORD_PATH.read_text(encoding="utf-8"))
    release_record["last_release"] = {
        "version": version,
        "app_commit": app_commit,
        "streamlib_commit": streamlib_commit,
        "streamlib_main_commit": streamlib_main_commit,
    }
    write_the_release_record(release_record)


def record_channel(channel, version):
    check_the_channel(channel)
    semver_parts(version)
    release_record = read_the_release_record(RELEASE_RECORD_PATH.read_text(encoding="utf-8"))
    release_record["channels"][channel] = version
    write_the_release_record(release_record)


def channel_version(channel):
    check_the_channel(channel)
    release_record = read_the_release_record(RELEASE_RECORD_PATH.read_text(encoding="utf-8"))
    write_outputs({"version": release_record["channels"][channel]})


def main(arguments):
    try:
        if arguments[:1] == ["release"] and len(arguments) <= 2:
            by_hand = arguments[1:] == ["--by-hand"]
            release(by_hand, None if by_hand or not arguments[1:] else arguments[1])
        elif len(arguments) == 3 and arguments[0] == "version-is-free":
            semver_parts(arguments[1])
            check_the_version_is_free(
                arguments[1], arguments[2], app_tag_commit=commit_of_tag_or_none(APP_REPOSITORY_URL, f"v{arguments[1]}")
            )
        elif len(arguments) == 2 and arguments[0] == "plan":
            plan(arguments[1])
        elif len(arguments) == 2 and arguments[0] == "pair":
            pair(arguments[1])
        elif len(arguments) == 5 and arguments[0] == "record":
            record(*arguments[1:])
        elif len(arguments) == 3 and arguments[0] == "record-channel":
            record_channel(*arguments[1:])
        elif len(arguments) == 2 and arguments[0] == "channel-version":
            channel_version(arguments[1])
        else:
            sys.exit(__doc__)
    except ShipRefused as refusal:
        print(f"::error::{refusal}")
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
