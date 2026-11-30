# Copyright 2019 The Bazel Authors. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Validate the pinned catalog against its version/URL source of truth."""

load(":catalog.bzl", "REMOTE_JDK_CONFIGS_LIST")
load(":repositories_util.bzl", "FLAT_CONFIGS")

def _check_sha256(name, sha256):
    if len(sha256) != 64:
        fail("expected a SHA-256 checksum for " + name)
    for character in sha256.elems():
        if character not in "0123456789abcdef":
            fail("invalid SHA-256 checksum for " + name)

def validate_pins(configs):
    """Fail during loading if hand-maintained pins are malformed.

    Args:
      configs: archive structs that have no generator to compare against.
    """
    names = {cfg.name: True for cfg in configs}
    if len(names) != len(configs):
        fail("duplicate JDK names in pins")
    for cfg in configs:
        if not cfg.urls:
            fail("expected at least one URL for " + cfg.name)
        _check_sha256(cfg.name, cfg.sha256)

def validate_configs(configs = REMOTE_JDK_CONFIGS_LIST):
    """Fail during loading if a catalog entry and its generator disagree."""
    actual = {cfg.name: cfg for cfg in configs}
    if len(actual) != len(configs):
        fail("duplicate JDK names in catalog")
    expected = {cfg.name: cfg for cfg in FLAT_CONFIGS}
    if sorted(actual.keys()) != sorted(expected.keys()):
        fail("JDK catalog names disagree with generator")
    for name, source in expected.items():
        cfg = actual[name]
        for field in ["version", "urls", "strip_prefix", "target_compatible_with", "patch_cmds"]:
            if getattr(cfg, field, []) != getattr(source, field, []):
                fail("JDK catalog mismatch for {}: {}".format(name, field))
        _check_sha256(name, cfg.sha256)
