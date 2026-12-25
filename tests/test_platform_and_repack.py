import os
import unittest
from unittest.mock import patch

from neonize.utils.platform import detect_linux_libc, generated_name
from tools.repack import ARCH, OS, compute_wheel_tag


class TestPlatformLibcAndNaming(unittest.TestCase):
    def test_detect_linux_libc_override(self):
        with patch.dict(os.environ, {"NEONIZE_LIBC": "musl"}):
            self.assertEqual(detect_linux_libc(), "musl")
        with patch.dict(os.environ, {"NEONIZE_LIBC": "glibc"}):
            self.assertEqual(detect_linux_libc(), "glibc")

    def test_generated_name_linux(self):
        self.assertEqual(
            generated_name("linux", "x86_64"),
            "neonize-linux-amd64.so",
        )
        self.assertEqual(
            generated_name("linux", "aarch64"),
            "neonize-linux-arm64.so",
        )

    def test_binder_fails_fast_on_musl(self):
        from neonize._binder import _ensure_supported_linux_libc

        with (
            patch("neonize._binder.system", return_value="Linux"),
            patch("neonize._binder.detect_linux_libc", return_value="musl"),
        ):
            with self.assertRaises(OSError) as ctx:
                _ensure_supported_linux_libc()
            self.assertIn("musl", str(ctx.exception))
            self.assertIn("STATIC_TLS", str(ctx.exception))

    def test_generated_name_other_platforms(self):
        self.assertEqual(generated_name("windows", "amd64"), "neonize-windows-amd64.dll")
        self.assertEqual(generated_name("darwin", "arm64"), "neonize-darwin-arm64.dylib")
        self.assertEqual(generated_name("android", "arm64"), "neonize-android-arm64.so")


class TestRepackWheelTags(unittest.TestCase):
    def test_os_auto_respects_overrides(self):
        self.assertEqual(OS.auto("linux", libc_override="glibc"), OS.LINUX)
        self.assertEqual(OS.auto("linux", libc_override="musl"), OS.MUSL_LINUX)
        self.assertEqual(OS.auto("windows"), OS.WINDOWS)
        self.assertEqual(OS.auto("darwin"), OS.MAC)

    def test_compute_wheel_tag_linux_glibc(self):
        self.assertEqual(
            compute_wheel_tag(OS.LINUX, ARCH.auto(OS.LINUX, "amd64")),
            "py3-none-manylinux_2_28_x86_64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.LINUX, ARCH.auto(OS.LINUX, "arm64")),
            "py3-none-manylinux_2_28_aarch64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.LINUX, ARCH.auto(OS.LINUX, "386")),
            "py3-none-manylinux_2_28_i686",
        )
        self.assertEqual(
            compute_wheel_tag(OS.LINUX, ARCH.auto(OS.LINUX, "s390x")),
            "py3-none-manylinux_2_28_s390x",
        )

    def test_compute_wheel_tag_linux_musl(self):
        self.assertEqual(
            compute_wheel_tag(OS.MUSL_LINUX, ARCH.auto(OS.MUSL_LINUX, "amd64")),
            "py3-none-musllinux_1_2_x86_64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.MUSL_LINUX, ARCH.auto(OS.MUSL_LINUX, "arm64")),
            "py3-none-musllinux_1_2_aarch64",
        )

    def test_compute_wheel_tag_windows_and_macos(self):
        self.assertEqual(
            compute_wheel_tag(OS.WINDOWS, ARCH.auto(OS.WINDOWS, "amd64")),
            "py3-none-win_amd64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.WINDOWS, ARCH.auto(OS.WINDOWS, "arm64")),
            "py3-none-win_arm64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.WINDOWS, ARCH.auto(OS.WINDOWS, "386")),
            "py3-none-win32",
        )
        self.assertEqual(
            compute_wheel_tag(OS.MAC, ARCH.auto(OS.MAC, "amd64")),
            "py3-none-macosx_12_0_x86_64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.MAC, ARCH.auto(OS.MAC, "arm64")),
            "py3-none-macosx_12_0_arm64",
        )

    def test_compute_wheel_tag_android(self):
        self.assertEqual(OS.auto("android"), OS.ANDROID)
        self.assertEqual(
            compute_wheel_tag(OS.ANDROID, ARCH.auto(OS.ANDROID, "arm64")),
            "py3-none-android_28_arm64_v8a",
        )
        self.assertEqual(
            compute_wheel_tag(OS.ANDROID, ARCH.auto(OS.ANDROID, "arm")),
            "py3-none-android_28_armeabi_v7a",
        )
        self.assertEqual(
            compute_wheel_tag(OS.ANDROID, ARCH.auto(OS.ANDROID, "amd64")),
            "py3-none-android_28_x86_64",
        )
        self.assertEqual(
            compute_wheel_tag(OS.ANDROID, ARCH.auto(OS.ANDROID, "386")),
            "py3-none-android_28_x86",
        )


if __name__ == "__main__":
    unittest.main()
