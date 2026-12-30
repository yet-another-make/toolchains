"""Tests for scripts/validate_yam.py that don't need a toolchain.

Run with: python3 -m unittest discover -s tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import runtimes  # noqa: E402
import validate_yam as vy  # noqa: E402
from smoke_test import Installed  # noqa: E402


def installed(root: str) -> Installed:
    use = runtimes.usage("x86_64-unknown-linux-gnu")
    return Installed(Path(root) / "tc", Path(root) / "out", use, Path(root))


class ConfigFileTest(unittest.TestCase):
    def test_holds_every_flag_the_recipe_uses(self):
        tc = installed("/t")
        lines = vy.config_file(tc).splitlines()
        for flag in tc.flags("compile") + tc.flags("link"):
            self.assertIn(f"${flag}" if flag.startswith("-l") else flag, lines)
        self.assertIn("-B/t/out/libcxx/lib", lines)

    def test_libraries_keep_their_order_and_come_after_inputs(self):
        lines = vy.config_file(installed("/t")).splitlines()
        self.assertEqual(
            [line for line in lines if line.startswith("$")], ["$-lc++", "$-lc++abi", "$-lunwind"]
        )

    def test_spaces_are_escaped(self):
        self.assertIn("-L/a\\ b/out/libcxx/lib", vy.config_file(installed("/a b")).splitlines())


class TestEnvTest(unittest.TestCase):
    def test_points_yam_at_the_toolchain_and_forbids_skipping(self):
        env = vy.test_env(installed("/t"), {"PATH": "/bin", "YAM_CXX": "other"})
        self.assertEqual(env["YAM_CXX"], "/t/tc/bin/clang++")
        self.assertEqual(env["YAM_CLANG_SCAN_DEPS"], "/t/tc/bin/clang-scan-deps")
        self.assertEqual((env["CI"], env["PATH"]), ("true", "/bin"))


if __name__ == "__main__":
    unittest.main()
