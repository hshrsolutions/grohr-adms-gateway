"""Archive a PyInstaller build for release: grohr-adms-gateway-<version>-<platform>.(zip|tar.gz) + .sha256.
Usage: python packaging/package.py <platform-name>   (run from the repo root after the PyInstaller build)"""

import hashlib
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from grohr_adms_gateway import __version__  # noqa: E402

name = sys.argv[1]
build = ROOT / "dist" / "grohr-adms-gateway"
stage = ROOT / "dist" / f"grohr-adms-gateway-{__version__}-{name}"
if stage.exists():
    shutil.rmtree(stage)
shutil.copytree(build, stage)
for f in ("README.md", "LICENSE", "CHANGELOG.md", "config.example.json", "docs/INSTALL.md", "docs/OPERATIONS.md"):
    src = ROOT / f
    if src.exists():
        shutil.copy2(src, stage / Path(f).name)
if name.startswith("windows"):
    archive = stage.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(stage.rglob("*")):
            z.write(p, p.relative_to(stage.parent))
else:
    archive = stage.parent / (stage.name + ".tar.gz")
    with tarfile.open(archive, "w:gz") as t:
        t.add(stage, arcname=stage.name)
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
(archive.parent / (archive.name + ".sha256")).write_text(f"{digest}  {archive.name}\n")
print(f"{archive}  {archive.stat().st_size / 2**20:.1f} MB  sha256 {digest}")
