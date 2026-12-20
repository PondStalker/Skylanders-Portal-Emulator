"""Builds the GoldHEN plugin (.prx) on Windows.

You need: LLVM (clang + ld.lld), the OpenOrbis PS4 toolchain and the GoldHEN plugin SDK. Say where they are in three variables:
  LLVM_BIN, OO_PS4_TOOLCHAIN, GOLDHEN_SDK
Then: python build.py <plugin folder> [more libraries]
  python build.py skylog SceUsbd      python build.py infpad SceUsbd      python build.py legopad
The plugin is <plugin folder>\\build\\<name>.prx
"""
import os
import subprocess
import sys
from pathlib import Path

LLVM, OO, SDK = (Path(os.environ.get(n, "")).resolve() for n in ("LLVM_BIN", "OO_PS4_TOOLCHAIN", "GOLDHEN_SDK"))
INC = ["-isysroot", str(OO), "-isystem", str(OO / "include"), "-isystem", str(OO / "include" / "orbis" / "_types"), "-I", str(SDK / "include")]
PS4 = ["--target=x86_64-pc-freebsd12-elf", "-fPIC", "-O2", "-march=btver2"] + INC
SDKFLAGS = ["-DORBIS=1", "-D__ORBIS__=1", "-DPS4=1", "-DOO=1", "-D__PS4__=1", "-DOOPS4=1", "-D__OOPS4__=1", "-D__BSD_VISIBLE=1", "-D_BSD_SOURCE=1",
            "-mtune=btver2", "-std=c11"]


def main():
    if len(sys.argv) < 2 or not (OO / "link.x").is_file() or not (SDK / "source").is_dir():
        sys.exit(__doc__)
    proj = Path(sys.argv[1]).resolve()
    name, b = proj.name, proj / "build"
    b.mkdir(exist_ok=True)

    def run(tool, *args):                  # inside the build folder with short names, so no folder of this PC ends up in the plugin
        subprocess.run([str(tool), *args], check=True, cwd=b, env=dict(os.environ, OO_PS4_TOOLCHAIN=str(OO)))
    clang, objs = LLVM / "clang.exe", []
    for src in sorted((SDK / "source").glob("*.c")):
        objs.append("sdk_%s.o" % src.stem)
        run(clang, *PS4, *SDKFLAGS, "-c", str(src), "-o", objs[-1])
    run(clang, "-target", "x86_64-pc-linux-gnu", "-ffreestanding", "-nostdlib", "-fno-builtin", "-fPIC", *INC, "-c", str(SDK / "crt" / "crtprx.c"), "-o", "crtprx.o")
    run(clang, *PS4, "-funwind-tables", "-Wall", "-Werror", "-Wno-unused-function", "-c", "../main.c", "-o", "main.o")
    run(LLVM / "ld.lld.exe", "-m", "elf_x86_64", "-pie", "--script", str(OO / "link.x"), "-e", "_init", "--eh-frame-hdr", "-L", str(OO / "lib"),
        "crtprx.o", *objs, "main.o", "-lSceLibcInternal", "-lkernel", "-lSceSysmodule", *("-l" + x for x in sys.argv[2:]), "-o", name + ".elf")
    run(OO / "bin" / "windows" / "create-fself.exe", "-in=%s.elf" % name, "-out=%s.oelf" % name, "--lib=%s.prx" % name, "--paid", "0x3800000000000011")
    print("built", b / (name + ".prx"), (b / (name + ".prx")).stat().st_size, "bytes")


if __name__ == "__main__":
    main()
