"""Pack logdetective into one runnable file: python3 build_pyz.py TARGET.pyz"""

import os
import shutil
import sys
import tempfile
import zipapp
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "logdetective"


def build(target: Path) -> None:
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(SOURCE, Path(folder, "app", "logdetective"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(SOURCE / "__main__.py", Path(folder, "app", "__main__.py"))
        for wheel in sorted((ROOT / "vendor").glob("*.whl")):  # bundled, so nothing to download
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(Path(folder, "app"))
        packed = target.with_name(target.name + ".new")
        zipapp.create_archive(Path(folder, "app"), packed, compressed=True)
        os.replace(packed, target)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
