# PyInstaller spec shared by the native Windows and macOS build scripts.
from pathlib import Path
import sys

root = Path(SPECPATH).parent
datas = [
    (str(root / "assets" / "clack-clack"), "assets/clack-clack"),
]
hiddenimports = ["PIL._tkinter_finder"]
if sys.platform == "win32":
    hiddenimports += ["pynput.keyboard._win32", "pynput.mouse._win32"]

a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
if sys.platform == "darwin":
    app = BUNDLE(
        EXE(
            pyz,
            a.scripts,
            a.binaries,
            a.datas,
            [],
            name="KeyboardPet",
            debug=False,
            bootloader_ignore_signals=False,
            strip=False,
            upx=False,
            console=False,
        ),
        name="KeyboardPet.app",
        icon=None,
        bundle_identifier="com.keyboardpet.app",
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="KeyboardPet",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name="KeyboardPet",
    )
