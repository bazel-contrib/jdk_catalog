# Copyright 2026 The Bazel Authors. All rights reserved.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from python.runfiles import runfiles

import update_jdk_catalog as updater


SOURCE = '''visibility("public")
# Keep this historical version in the comment: 17.70.111-ca-jdk17.0.21.
_RELEASE_CONFIGS = {
    "17": {
        "zulu": {
            "release": "17.70.111-ca-jdk17.0.21",
            "platforms": {"macos": ["x86_64"]},
        },
    },
    "25": {},
}
_STRIP_PREFIX_OVERRIDES = {"remotejdk11_win_arm64": "jdk-11.0.32+9"}
'''

PINS = '''REMOTE_JDK_CONFIGS_LIST = [
    struct(
        name = "remotejdk17_macos",
        sha256 = "''' + "a" * 64 + '''",
        strip_prefix = "old",
        urls = ["https://example.test/old", "https://mirror.bazel.build/old"],
        version = "17",
        target_compatible_with = ["@platforms//os:macos", "@platforms//cpu:x86_64"],
        patch_cmds = ["ln -s Contents/Home/* ."],
    ),
]
'''


class UpdateJdkCatalogTest(unittest.TestCase):
    def test_catalog_pins_and_module_imports_cover_same_platforms(self):
        files = runfiles.Create()
        module = updater.ast.parse(Path(files.Rlocation("_main/MODULE.bazel")).read_text())
        imports = next(node.value for node in module.body
                       if isinstance(node, updater.ast.Expr)
                       and isinstance(node.value, updater.ast.ListComp)
                       and isinstance(node.value.elt, updater.ast.Call)
                       and node.value.elt.func.id == "use_repo")
        versions, platforms = [updater.ast.literal_eval(g.iter)
                               for g in imports.generators]
        imported = {"remotejdk" + v + "_" + platform
                    for v in versions for platform in platforms}
        expected = set()
        for path, variable, version in [
            ("jdk/catalog.bzl", "REMOTE_JDK_CONFIGS_LIST", "25"),
            ("jdk/repositories.bzl", "_JDK27_CONFIGS", "27"),
        ]:
            pins = updater.assignment(Path(files.Rlocation("_main/" + path)).read_text(),
                                      variable)
            configs = [{k.arg: updater.ast.literal_eval(k.value)
                        for k in pin.keywords} for pin in pins.elts]
            configs = [cfg for cfg in configs if cfg["version"] == version]
            self.assertEqual(len(configs), len(platforms))
            expected.update(cfg["name"] for cfg in configs)
            windows_arm64 = next(cfg for cfg in configs
                                 if cfg["name"] == "remotejdk" + version + "_win_arm64")
            self.assertEqual(windows_arm64["target_compatible_with"],
                             ["@platforms//os:windows", "@platforms//cpu:arm64"])
        self.assertEqual(imported, expected)

    def test_bellsoft_uses_full_ga_jdk_and_published_sha256(self):
        builds = [
            {"GA": True, "bundleType": "jdk-lite", "featureVersion": 27},
            {"GA": False, "bundleType": "jdk", "featureVersion": 27},
            {"GA": True, "bundleType": "jdk", "featureVersion": 27,
             "version": "27.0.1.1+5", "filename": "bellsoft-jdk27-win-arm64.zip"},
        ]
        release = {"assets": [{"name": "bellsoft-jdk27-win-arm64.zip",
                               "browser_download_url": "https://example.test/jdk.zip",
                               "digest": "sha256:" + "b" * 64}]}
        with (patch.object(updater, "curl_json", side_effect=[builds, release]),
              patch.object(updater, "archive_root", return_value="jdk-27.0.1.1")):
            self.assertEqual(updater.bellsoft_build("27"),
                             ("https://example.test/jdk.zip", "jdk-27.0.1.1", "b" * 64))

    def test_bellsoft_requires_sha256_not_sha1(self):
        builds = [{"GA": True, "bundleType": "jdk", "featureVersion": 27,
                   "version": "27.0.1.1+5", "filename": "jdk.zip"}]
        release = {"assets": [{"name": "jdk.zip", "digest": "sha1:" + "a" * 40}]}
        with patch.object(updater, "curl_json", side_effect=[builds, release]):
            with self.assertRaisesRegex(ValueError, "Missing published SHA-256"):
                updater.bellsoft_build("27")

    def test_bellsoft_picks_newest_when_multiple_ga_builds(self):
        builds = [
            {"GA": True, "bundleType": "jdk", "featureVersion": 27,
             "version": "27.0.1.0.3+5", "filename": "psu.zip"},
            {"GA": True, "bundleType": "jdk", "featureVersion": 27,
             "version": "27.0.1.1+5", "filename": "cspu.zip"},
        ]
        release = {"assets": [{"name": "cspu.zip",
                               "browser_download_url": "https://example.test/cspu.zip",
                               "digest": "sha256:" + "c" * 64}]}
        with (patch.object(updater, "curl_json", side_effect=[builds, release]),
              patch.object(updater, "archive_root", return_value="jdk-27.0.1.1")):
            self.assertEqual(updater.bellsoft_build("27"),
                             ("https://example.test/cspu.zip", "jdk-27.0.1.1", "c" * 64))

    def test_common_release_waits_for_all_configured_architectures(self):
        releases = [
            {"release_name": "jdk-25.0.5.1+2", "binaries": [{"architecture": "ppc64le"}]},
            {"release_name": "jdk-25.0.5+8", "binaries": [
                {"architecture": "ppc64le"}, {"architecture": "riscv64"}]},
        ]
        with patch.object(updater, "curl_json", return_value=releases):
            release, binaries = updater.common_temurin_release("25", ["ppc64le", "riscv64"])
        self.assertEqual(release, "jdk-25.0.5+8")
        self.assertEqual(set(binaries), {"ppc64le", "riscv64"})

    def test_missing_common_release_is_an_error(self):
        releases = [{"release_name": "jdk-25.0.5.1+2", "binaries": [{"architecture": "ppc64le"}]}]
        with patch.object(updater, "curl_json", return_value=releases):
            with self.assertRaisesRegex(ValueError, "No common Temurin"):
                updater.common_temurin_release("25", ["ppc64le", "riscv64"])

    def test_microsoft_accepts_legacy_and_revised_package_names(self):
        vendors = {"microsoft": {"platforms": {"windows": ["arm64"]}}}
        for release in ["11.0.33.1", "11.0.33.1-1"]:
            with self.subTest(release=release):
                url = ("https://aka.ms/download-jdk/microsoft-jdk-"
                       + release + "-windows-aarch64.zip")
                page = f'<a href="{url}">ZIP</a>'
                prefix = "jdk-11.0.33.1+1"
                with (patch.object(updater, "curl_text", side_effect=[page, "a" * 64]) as fetch,
                      patch.object(updater, "archive_root", return_value=prefix) as root):
                    pins, releases, overrides = updater.fetch_lts("11", vendors)
                self.assertEqual(pins["remotejdk11_win_arm64"], dict(
                    url=url, strip_prefix=prefix, sha256="a" * 64))
                self.assertEqual(releases, {("11", "microsoft"): release})
                self.assertEqual(overrides, {"remotejdk11_win_arm64": prefix})
                self.assertEqual(fetch.call_args_list[1].args,
                                 (url + ".sha256sum.txt",))
                root.assert_called_once_with(url, "zip")

    def test_microsoft_orders_java_versions_and_package_revisions_numerically(self):
        vendors = {"microsoft": {"platforms": {"windows": ["arm64"]}}}
        base = "https://aka.ms/download-jdk/microsoft-jdk-"
        for versions, expected in [
            (["11.0.9-99", "11.0.33.1"], "11.0.33.1"),
            (["11.0.33.1-2", "11.0.33.1-10"], "11.0.33.1-10"),
            (["11.0.33.1-1", "11.0.33.1"], "11.0.33.1-1"),
        ]:
            with self.subTest(versions=versions):
                page = "".join(f"<a href='{base}{v}-windows-aarch64.zip'>ZIP</a>"
                               for v in versions)
                page += (f'<a href="{base}11.0.99-windows-x64.zip">x64</a>'
                         f'<a href="{base}17.0.99-windows-aarch64.zip">JDK 17</a>'
                         f'<a href="{base}11.0.99-windows-aarch64.zip.sig">sig</a>')
                runtime_version = expected.split("-")[0]
                with (patch.object(updater, "curl_text", side_effect=[page, "a" * 64]),
                      patch.object(updater, "archive_root",
                                   return_value=f"jdk-{runtime_version}+1")):
                    pins, releases, _ = updater.fetch_lts("11", vendors)
                self.assertEqual(releases["11", "microsoft"], expected)
                self.assertEqual(pins["remotejdk11_win_arm64"]["url"],
                                 base + expected + "-windows-aarch64.zip")

    def test_microsoft_rejects_archive_for_a_different_runtime_version(self):
        vendors = {"microsoft": {"platforms": {"windows": ["arm64"]}}}
        page = ('<a href="https://aka.ms/download-jdk/'
                'microsoft-jdk-11.0.33.1-1-windows-aarch64.zip">ZIP</a>')
        with (patch.object(updater, "curl_text", side_effect=[page, "a" * 64]),
              patch.object(updater, "archive_root", return_value="jdk-11.0.32+1")):
            with self.assertRaisesRegex(ValueError, "Unexpected Microsoft archive root"):
                updater.fetch_lts("11", vendors)

    def test_generator_update_preserves_comments_and_platforms(self):
        result = updater.replace_source_values(
            SOURCE, {("17", "zulu"): "17.70.201-ca-jdk17.0.21.1"},
            {"remotejdk11_win_arm64": "jdk-11.0.33.1+1"})
        self.assertIn("historical version in the comment: 17.70.111-ca-jdk17.0.21", result)
        self.assertIn('"release": "17.70.201-ca-jdk17.0.21.1"', result)
        self.assertIn('"platforms": {"macos": ["x86_64"]}', result)
        self.assertIn('"jdk-11.0.33.1+1"', result)

    def test_pin_update_preserves_mac_layout_and_major_selector(self):
        updates = {"remotejdk17_macos": dict(
            url="https://example.test/new", strip_prefix="new", sha256="b" * 64)}
        result = updater.replace_pins(PINS, "REMOTE_JDK_CONFIGS_LIST", updates)
        self.assertIn('patch_cmds = ["ln -s Contents/Home/* ."]', result)
        self.assertIn('version = "17"', result)
        self.assertIn('"https://mirror.bazel.build/example.test/new"', result)
        self.assertEqual(result, updater.replace_pins(result, "REMOTE_JDK_CONFIGS_LIST", updates))

    def test_invalid_checksum_is_rejected(self):
        updates = {"remotejdk17_macos": dict(url="https://example.test/new",
                                            strip_prefix="new", sha256="bad")}
        with self.assertRaisesRegex(ValueError, "Invalid vendor SHA-256"):
            updater.replace_pins(PINS, "REMOTE_JDK_CONFIGS_LIST", updates)

    def test_archive_root_mismatch_is_rejected(self):
        updates = {"remotejdk17_macos": dict(url="https://example.test/new.tar.gz",
                                            strip_prefix="new", sha256="b" * 64)}
        with patch.object(updater, "archive_root", return_value="unexpected"):
            with self.assertRaisesRegex(ValueError, "Archive root mismatch"):
                updater.replace_pins(PINS, "REMOTE_JDK_CONFIGS_LIST", updates, True)

    def test_new_unregistered_platform_is_rejected(self):
        updates = {"remotejdk17_new_platform": dict(url="https://example.test/new",
                                                   strip_prefix="new", sha256="b" * 64)}
        with self.assertRaisesRegex(ValueError, "unregistered JDK repositories"):
            updater.replace_pins(PINS, "REMOTE_JDK_CONFIGS_LIST", updates)

    def test_dry_run_selects_all_versions_and_changes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "jdk").mkdir()
            source = root / "jdk/repositories_util.bzl"
            source.write_text(SOURCE)
            with (patch.object(updater, "__file__", str(root / "tools/updater.py")),
                  patch.object(updater, "plan_updates", return_value={source: "changed"}) as plan,
                  patch("sys.stdout", new_callable=io.StringIO)):
                self.assertEqual(updater.main(["--all", "--dry-run"]), 1)
            plan.assert_called_once_with(root, ["17", "25", "27"], False)
            self.assertEqual(source.read_text(), SOURCE)

    def test_later_vendor_failure_leaves_all_files_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "jdk").mkdir()
            source = root / "jdk/repositories_util.bzl"
            source.write_text(SOURCE)
            with (patch.object(updater, "__file__", str(root / "tools/updater.py")),
                  patch.object(updater, "fetch_lts", side_effect=[({}, {}, {}), ValueError("vendor offline")]),
                  patch("sys.stdout", new_callable=io.StringIO),
                  patch("sys.stderr", new_callable=io.StringIO)):
                self.assertEqual(updater.main(["--all"]), 2)
            self.assertEqual(source.read_text(), SOURCE)
            self.assertEqual(list((root / "jdk").iterdir()), [source])


if __name__ == "__main__":
    unittest.main()
