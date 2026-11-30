"""Compile the PPPoker window scout with the installed Xcode tools."""

import os
import platform
import subprocess
import tempfile
from pathlib import Path


def build():
    if platform.system() != "Darwin":
        raise RuntimeError("El detector de ventanas requiere macOS 14 o posterior.")
    folder = Path(__file__).resolve().parent
    work = folder / ".build"
    work.mkdir(exist_ok=True)
    source = folder / "PPPokerScout.swift"
    binary = work / "PPPokerScout"
    if binary.exists() and binary.stat().st_mtime_ns >= max(
            file.stat().st_mtime_ns for file in (source, Path(__file__))):
        return binary
    # Replace only after successful linking; concurrent launches never see a
    # partially written executable.
    with tempfile.TemporaryDirectory(dir=work) as staging:
        output = Path(staging) / "PPPokerScout"
        subprocess.run(["xcrun", "swiftc", "-O", "-parse-as-library", "-target",
                        f"{platform.machine()}-apple-macosx14.0",
                        "-module-cache-path", str(work / "ModuleCache"),
                        str(source), "-o", str(output)], check=True)
        os.replace(output, binary)
    return binary


if __name__ == "__main__":
    print(build())
