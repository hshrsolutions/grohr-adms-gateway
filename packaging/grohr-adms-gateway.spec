# PyInstaller spec — one-folder build (fast start, nothing unpacked to TEMP at run time, service-friendly).
# Build:  pyinstaller --noconfirm --clean packaging/grohr-adms-gateway.spec
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hidden = (collect_submodules("uvicorn") + collect_submodules("grohr_adms_gateway")
          + ["h11", "anyio._backends._asyncio"])
datas = collect_data_files("tzdata") + collect_data_files("certifi")
if sys.platform == "win32":
    hidden += ["win32timezone", "servicemanager", "win32serviceutil", "win32service", "win32event"]

a = Analysis(["entry.py"], pathex=[".."], hiddenimports=hidden, datas=datas,
             excludes=["tkinter", "unittest", "pydoc_data", "uvloop", "httptools", "watchfiles", "websockets",
                       "pytest"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="grohr-adms-gateway", console=True,
          strip=False, upx=False, version="version_info.txt" if sys.platform == "win32" else None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="grohr-adms-gateway")
