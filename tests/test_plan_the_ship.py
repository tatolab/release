# Copyright (c) 2025 Tatolab LLC
# SPDX-License-Identifier: GPL-3.0-only
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import plan_the_ship  # noqa: E402

RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE = {"runtime_version": "0.71.7", "app_version": "0.71.8"}


def published(version, *, leave_out=(), manifest_version=None, release_assets=None):
    served_paths = set(plan_the_ship.runtime_files_of(version) + plan_the_ship.app_files_of(version)) - set(leave_out)
    base = f"{plan_the_ship.GET_TATOLAB_COM_URL}/"
    return {
        "is_served": lambda url: url.removeprefix(base) in served_paths,
        "read_text": lambda url: f"version: {manifest_version or version}\nfiles: []\n",
        "app_release_assets": lambda _: {f"Tato-Studio-{version}-arm64.dmg"} if release_assets is None else release_assets,
    }


class StaleRequests(unittest.TestCase):
    def test_a_version_older_than_either_recorded_half_is_stale(self):
        self.assertTrue(plan_the_ship.is_stale("0.71.7", RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE))
        self.assertTrue(plan_the_ship.is_stale("0.70.99", RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE))

    def test_the_newest_recorded_version_again_is_a_rerun_not_stale(self):
        self.assertFalse(plan_the_ship.is_stale("0.71.8", RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE))

    def test_versions_compare_as_numbers_not_text(self):
        self.assertFalse(plan_the_ship.is_stale("0.72.0", RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE))
        self.assertFalse(plan_the_ship.is_stale("0.71.10", RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE))

    def test_a_version_that_is_not_x_y_z_is_refused(self):
        with self.assertRaises(plan_the_ship.ShipRefused):
            plan_the_ship.is_stale("v0.72.0", RECORD_BEFORE_THE_FIRST_MATCHED_RELEASE)


class ThePair(unittest.TestCase):
    def test_a_fully_published_pair_ships(self):
        plan_the_ship.check_the_pair("0.72.0", **published("0.72.0"))

    def test_a_pair_without_its_runtime_tarball_is_refused(self):
        with self.assertRaisesRegex(plan_the_ship.ShipRefused, "tatolab-runtime-0.72.0-x86_64-linux.tar.gz"):
            plan_the_ship.check_the_pair(
                "0.72.0", **published("0.72.0", leave_out=["releases/0.72.0/tatolab-runtime-0.72.0-x86_64-linux.tar.gz"])
            )

    def test_a_pair_without_an_app_feed_manifest_is_refused(self):
        with self.assertRaisesRegex(plan_the_ship.ShipRefused, "latest-linux.yml"):
            plan_the_ship.check_the_pair("0.72.0", **published("0.72.0", leave_out=["app/releases/0.72.0/latest-linux.yml"]))

    def test_a_manifest_naming_another_version_is_refused(self):
        with self.assertRaisesRegex(plan_the_ship.ShipRefused, "names version 0.71.9"):
            plan_the_ship.check_the_pair("0.72.0", **published("0.72.0", manifest_version="0.71.9"))

    def test_a_pair_whose_github_release_lacks_the_dmg_is_refused(self):
        with self.assertRaisesRegex(plan_the_ship.ShipRefused, "carries no Tato-Studio-0.72.0-arm64.dmg"):
            plan_the_ship.check_the_pair("0.72.0", **published("0.72.0", release_assets=set()))


class WhetherARunReleases(unittest.TestCase):
    RECORD = {"streamlib_main_commit": "s1", "app_commit": "a1"}

    def test_nothing_moved_releases_nothing(self):
        self.assertFalse(plan_the_ship.main_moved(self.RECORD, "s1", "a1"))

    def test_a_streamlib_merge_or_an_app_merge_releases(self):
        self.assertTrue(plan_the_ship.main_moved(self.RECORD, "s2", "a1"))
        self.assertTrue(plan_the_ship.main_moved(self.RECORD, "s1", "a2"))

    def test_a_record_from_before_main_commits_were_kept_releases(self):
        self.assertTrue(plan_the_ship.main_moved({"app_commit": "a1"}, "s1", "a1"))

    def test_a_runtime_that_carries_the_pin_and_its_contract_can_carry_the_app(self):
        self.assertIsNone(
            plan_the_ship.why_the_runtime_cannot_carry_the_app(
                pin_is_contained=True, pinned_contract_version=5, main_contract_version=5
            )
        )

    def test_a_runtime_without_the_pinned_commit_cannot(self):
        self.assertIn(
            "does not contain",
            plan_the_ship.why_the_runtime_cannot_carry_the_app(
                pin_is_contained=False, pinned_contract_version=5, main_contract_version=5
            ),
        )

    def test_a_runtime_serving_another_contract_version_cannot(self):
        self.assertIn(
            "control contract version 6",
            plan_the_ship.why_the_runtime_cannot_carry_the_app(
                pin_is_contained=True, pinned_contract_version=5, main_contract_version=6
            ),
        )


class AFreeVersion(unittest.TestCase):
    def test_a_version_the_app_never_shipped_is_free(self):
        plan_the_ship.check_the_version_is_free("0.72.0", "a1", app_tag_commit=None)

    def test_a_rerun_of_the_same_commit_is_free(self):
        plan_the_ship.check_the_version_is_free("0.72.0", "a1", app_tag_commit="a1")

    def test_a_version_the_app_shipped_from_another_commit_is_refused(self):
        with self.assertRaisesRegex(plan_the_ship.ShipRefused, "already shipped from tatolab-app a0"):
            plan_the_ship.check_the_version_is_free("0.72.0", "a1", app_tag_commit="a0")


class UpdateManifests(unittest.TestCase):
    def test_the_version_line_is_read(self):
        self.assertEqual(plan_the_ship.update_manifest_version("version: 0.72.0\nfiles:\n  - url: x\n"), "0.72.0")

    def test_a_manifest_without_a_version_line_has_none(self):
        self.assertIsNone(plan_the_ship.update_manifest_version("files: []\n"))


if __name__ == "__main__":
    unittest.main()
