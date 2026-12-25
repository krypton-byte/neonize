import os
import platform
import shutil
import subprocess
from enum import Enum
from pathlib import Path

from .version import Version

WORKDIR = Path(__file__).parent.parent


def _resolve_target() -> tuple[str, str, str]:
    os_name = (os.environ.get("GOOS") or platform.system()).lower()
    arch_name = (os.environ.get("GOARCH") or platform.machine()).lower()
    arch_name = {
        "aarch64": "arm64",
        "x86_64": "amd64",
    }.get(arch_name, arch_name)
    libc_override = os.environ.get("NEONIZE_LIBC", "").strip().lower()
    return os_name, arch_name, libc_override


def check_libc() -> str:
    override = os.environ.get("NEONIZE_LIBC", "").strip().lower()
    if override == "musl":
        return "musl libc"
    if override == "glibc":
        return "glibc"

    # Check with ldd --version
    try:
        result = subprocess.run(["ldd", "--version"], capture_output=True, text=True)
        output = (result.stdout + result.stderr).lower()
        if "musl" in output:
            return "musl libc"
        if "glibc" in output or "gnu libc" in output:
            return "glibc"
    except Exception:
        pass

    # Check libc.so.6 in /lib or /lib64
    for path in ("/lib/libc.so.6", "/lib64/libc.so.6"):
        if os.path.isfile(path):
            try:
                result = subprocess.run([path], capture_output=True, text=True)
                output = (result.stdout + result.stderr).lower()
                if "musl" in output:
                    return "musl libc"
                if "glibc" in output or "gnu libc" in output:
                    return "glibc"
            except Exception:
                pass

    return "Unknown libc type"


class OS(Enum):
    MAC = "macosx"
    LINUX = "manylinux_2_28"
    MUSL_LINUX = "musllinux_1_2"
    WINDOWS = "win"
    ANDROID = "android_28"

    @classmethod
    def auto(cls, os_name: str | None = None, libc_override: str = "") -> "OS":
        resolved_os = (os_name or os.environ.get("GOOS") or platform.system()).lower()
        if resolved_os == "windows":
            return cls.WINDOWS
        if resolved_os == "android":
            return cls.ANDROID
        if resolved_os == "linux":
            if libc_override == "musl":
                return cls.MUSL_LINUX
            if libc_override == "glibc":
                return cls.LINUX
            libc = check_libc()
            if libc == "musl libc":
                return cls.MUSL_LINUX
            if libc == "glibc":
                return cls.LINUX
            raise OSError("Unsupported libc type: " + libc)
        if resolved_os == "darwin":
            return cls.MAC
        raise OSError(
            "The binary for your operating system is not yet available. Please check back later."
        )


class ARCH(Enum):
    X86_64 = "x86_64"
    X86 = "x86"
    AMD64 = "amd64"
    AARCH64 = "aarch64"
    I386 = "i686"
    S390X = "s390x"
    ARM = "armv7l"
    ARM64 = "arm64"
    RISCV64 = "riscv64"
    PPC64LE = "ppc64le"
    ANDROID_ARM64 = "arm64_v8a"
    ANDROID_ARM = "armeabi_v7a"

    @classmethod
    def auto(cls, target_os: OS, arch_name: str | None = None) -> "ARCH":
        resolved_arch = (arch_name or os.environ.get("GOARCH") or platform.machine()).lower()
        resolved_arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(resolved_arch, resolved_arch)

        if target_os == OS.ANDROID:
            android_map = {
                "arm64": cls.ANDROID_ARM64,
                "arm": cls.ANDROID_ARM,
                "amd64": cls.X86_64,
                "386": cls.X86,
            }
            if resolved_arch in android_map:
                return android_map[resolved_arch]
            raise OSError(f"Unsupported Android architecture: {resolved_arch}")

        if resolved_arch == "arm64":
            if target_os in (OS.MAC, OS.WINDOWS):
                return cls.ARM64
            return cls.AARCH64
        if resolved_arch == "amd64":
            if target_os == OS.WINDOWS:
                return cls.AMD64
            return cls.X86_64
        if resolved_arch == "386":
            if target_os == OS.WINDOWS:
                return cls.X86
            return cls.I386
        if resolved_arch == "arm":
            return cls.ARM
        if resolved_arch == "s390x":
            return cls.S390X
        if resolved_arch == "ppc64le":
            return cls.PPC64LE
        if resolved_arch == "riscv64":
            return cls.RISCV64
        raise OSError(f"Unsupported architecture: {resolved_arch}")


def compute_wheel_tag(target_os: OS, target_arch: ARCH) -> str:
    """Compute the PEP 425 wheel tag for the given target OS and architecture."""
    if target_os == OS.WINDOWS and target_arch == ARCH.X86:
        return "py3-none-win32"
    arch_value = target_arch.value
    if target_os == OS.MAC:
        arch_value = f"12_0_{arch_value}"
    return f"py3-none-{target_os.value}_{arch_value}"


def repack(_os: OS, arch: ARCH) -> None:
    dist_dir = WORKDIR / "dist"
    fname = f"neonize-{Version().version_pypi_standard}"
    wheel_name = f"{fname}-py3-none-any.whl"
    source_wheel = dist_dir / wheel_name
    if not source_wheel.exists():
        raise FileNotFoundError(
            f"General wheel not found: {source_wheel}. Hint: run 'uv build --wheel'"
        )

    tag = compute_wheel_tag(_os, arch)
    subprocess.run(["wheel", "unpack", str(source_wheel)], cwd=dist_dir, check=True)
    wheel_file = dist_dir / fname / f"{fname}.dist-info" / "WHEEL"
    content = wheel_file.read_text()
    updated = content.replace("py3-none-any", tag)
    wheel_file.write_text(updated)
    print(f"Repacking wheel with tag: {tag}")

    subprocess.run(["wheel", "pack", str(dist_dir / fname)], cwd=dist_dir, check=True)
    source_wheel.unlink()
    tarball = dist_dir / f"{fname}.tar.gz"
    if tarball.exists():
        tarball.unlink()
    shutil.rmtree(dist_dir / fname)


if __name__ == "__main__":
    os_name, arch_name, libc_override = _resolve_target()
    target_os = OS.auto(os_name=os_name, libc_override=libc_override)
    target_arch = ARCH.auto(target_os, arch_name=arch_name)
    repack(target_os, target_arch)
