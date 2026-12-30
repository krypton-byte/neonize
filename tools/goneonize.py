import argparse
import glob
import importlib.util
import os
import platform
import shlex
import shutil
import subprocess
from pathlib import Path

from .version import Version


def _load_platform_module():
    # Load neonize/utils/platform.py directly without importing neonize/__init__.py,
    # because __init__ triggers _binder.py before the .so has been built.
    platform_path = Path(__file__).parent.parent / "neonize" / "utils" / "platform.py"
    spec = importlib.util.spec_from_file_location("_neonize_platform", platform_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_platform_mod = _load_platform_module()
arch_normalizer = _platform_mod.arch_normalizer
generated_name = _platform_mod.generated_name

cwd = (Path(__file__).parent.parent / "goneonize/").__str__()
# shell = [
#     "protoc --go_out=. Neonize.proto def.proto",
#     "protoc --python_out=../neonize/proto --mypy_out=../neonize/proto def.proto Neonize.proto",
#     "protoc --go_out=. --go-grpc_out=. -I . Neonize.proto def.proto",
# ]
shell = [
    "protoc --go_out=. --go_opt=paths=source_relative Neonize.proto",
    "protoc --python_out=../../neonize/proto --mypy_out=../../neonize/proto Neonize.proto",
    *[
        f"protoc --python_out=../../neonize/proto --mypy_out=../../neonize/proto {path}"
        for path in glob.glob("*/*.proto", root_dir=cwd + "/defproto")
    ],
    # "protoc --go_out=. --go-grpc_out=. -I . Neonize.proto def.proto",
]


def __build():
    args = argparse.ArgumentParser()
    args.add_argument("--os", default=platform.system().lower())
    args.add_argument("--arch", default=platform.machine().lower())
    parse = args.parse_args()
    filename = generated_name(parse.os, parse.arch)
    for sh in shell:
        subprocess.call(shlex.split(sh), cwd=cwd)
    if (Path(cwd) / "defproto").exists():
        shutil.rmtree(f"{cwd}/defproto")
    os.mkdir(f"{cwd}/defproto")
    os.rename(f"{cwd}/github.com/krypton-byte/neonize/defproto/", f"{cwd}/defproto")
    shutil.rmtree(f"{cwd}/github.com")
    build_env = os.environ.copy()
    build_env["CGO_ENABLED"] = "1"
    subprocess.run(
        shlex.split(f"go build -buildmode=c-shared -ldflags=-s -o {filename} main.go"),
        cwd=cwd,
        env=build_env,
        check=True,
    )
    if (Path(cwd).parent / filename).exists():
        os.remove(os.path.dirname(cwd) + "/" + filename)
    os.rename(f"{cwd}/{filename}", os.path.dirname(cwd) + "/" + filename)


def build_proto():
    with open(cwd + "/Neonize.proto", "rb") as file:
        with open(cwd + "/defproto/Neonize.proto", "wb") as wf:
            wf.write(file.read())
    for sh in shell:
        subprocess.call(shlex.split(sh), cwd=cwd + "/defproto")
    # Ship the .proto sources next to the generated *_pb2 for readable field docs (#249).
    proto_out = Path(cwd).parent / "neonize" / "proto"
    for src in Path(cwd, "defproto").glob("**/*.proto"):
        dst = proto_out / src.relative_to(Path(cwd, "defproto"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)

    # if (Path(cwd) / "defproto").exists():
    #     shutil.rmtree(f"{cwd}/defproto")
    # os.mkdir(f"{cwd}/defproto")
    # os.rename(f"{cwd}/github.com/krypton-byte/neonize/defproto/", f"{cwd}/defproto")
    # shutil.rmtree(f"{cwd}/github.com")


def build_neonize(smart: bool = False):
    version = Version()
    if smart and version.goneonize != version.neonize:
        print("goneonize version unchanged, skipping goneonize build.")
        return
    os_name = os.environ.get("GOOS") or platform.system().lower()
    arch_name = os.environ.get("GOARCH") or platform.machine().lower()
    print(f"os: {os_name}, arch: {arch_name}")
    filename = generated_name(os_name, arch_name)
    print(filename)
    build_env = os.environ.copy()
    build_env["CGO_ENABLED"] = "1"
    subprocess.run(
        shlex.split(f"go build -buildmode=c-shared -ldflags=-s -o {filename}"),
        cwd=cwd,
        env=build_env,
        check=True,
    )
    output_dir = Path(cwd).parent / "neonize"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / filename
    output_path.unlink(missing_ok=True)
    (Path(cwd) / filename).replace(output_path)


def build():
    args = argparse.ArgumentParser()
    sub = args.add_subparsers(dest="build", required=True)
    goparser = sub.add_parser("goneonize")
    goparser.add_argument("--smart", action="store_true", default=False)
    # arg.add_argument("--out", type=str, default=os.path.dirname(cwd) + "/neonize/")
    sub.add_parser("proto")
    sub.add_parser("all")
    parse = args.parse_args()
    smart = parse.smart if hasattr(parse, "smart") else False
    match parse.build:
        case "goneonize":
            build_neonize(smart=smart)
        case "proto":
            build_proto()
        case "all":
            build_proto()
            build_neonize(smart=smart)


def build_android():
    filename = generated_name("android", "aarch4")
    for sh in shell:
        subprocess.call(shlex.split(sh), cwd=cwd)
    if (Path(cwd) / "defproto").exists():
        shutil.rmtree(f"{cwd}/defproto")
    os.mkdir(f"{cwd}/defproto")
    os.rename(f"{cwd}/github.com/krypton-byte/neonize/defproto/", f"{cwd}/defproto")
    shutil.rmtree(f"{cwd}/github.com")
    os.environ.update(
        {
            "CGO_ENABLED": "1",
            "CC": "/home/krypton-byte/Pictures/android-ndk-r26b/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android28-clang",
            "CXX": "/home/krypton-byte/Pictures/android-ndk-r26b/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android28-clang++",
        }
    )
    subprocess.call(
        shlex.split(f"go build -buildmode=c-shared -ldflags=-s -o {filename} main.go"),
        cwd=cwd,
        env=os.environ,
    )
    if (Path(cwd).parent / filename).exists():
        os.remove(os.path.dirname(cwd) + "/" + filename)
    os.rename(f"{cwd}/{filename}", os.path.dirname(cwd) + "/" + filename)
    # command = shlex.split("build.bat " if os.name == "nt" else "bash build.sh "+platform.machine())
    # subprocess.call(
    #     command,
    #     cwd=os.path.dirname(__file__),
    #     env=os.environ.update({"build_neonize": "1"}),
    #     shell=os.name == "nt",
    # )


if __name__ == "__main__":
    build()
