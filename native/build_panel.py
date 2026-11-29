"""Build the Finder-launchable session panel alongside the project's Python backend."""
import os
from pathlib import Path
import platform
import plistlib
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'Panel de poker.app'


def build():
    source = ROOT / 'native/SessionPanel.swift'
    work = source.parent / '.build'
    work.mkdir(exist_ok=True)
    contents = APP / 'Contents'
    binaries = contents / 'MacOS'
    binaries.mkdir(parents=True, exist_ok=True)
    binary = binaries / 'SessionPanel'
    plist = contents / 'Info.plist'
    spec = dict(CFBundleExecutable='SessionPanel', CFBundleIdentifier='local.pokerpractica.sessionpanel',
                CFBundleName='Panel de poker', CFBundleDisplayName='Panel de poker',
                CFBundlePackageType='APPL', CFBundleShortVersionString='1.0', CFBundleVersion='1',
                LSMinimumSystemVersion='14.0', NSHighResolutionCapable=True,
                NSHumanReadableCopyright='Mesa local de práctica')
    if not plist.is_file() or plistlib.loads(plist.read_bytes()) != spec:
        plist.write_bytes(plistlib.dumps(spec))
    if binary.is_file() and binary.stat().st_mtime_ns >= max(source.stat().st_mtime_ns,Path(__file__).stat().st_mtime_ns):
        return APP
    with tempfile.TemporaryDirectory(dir=work) as staging:
        output = Path(staging) / 'SessionPanel'
        subprocess.run(['xcrun','swiftc','-O','-parse-as-library','-target',
                        f'{platform.machine()}-apple-macosx14.0','-module-cache-path',str(work/'ModuleCache'),
                        str(source),'-o',str(output)], check=True)
        os.replace(output,binary)
    return APP


if __name__ == '__main__':
    print(build())
