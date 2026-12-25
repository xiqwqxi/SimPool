"""Build the game-free Windows runtime from explicitly selected artifacts."""

import argparse
import csv
import json
from base64 import urlsafe_b64encode
from hashlib import sha256
from io import StringIO
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "vendor/arkrogue/src/arkrogue/release"
PTH = b"""python312.zip
.
../../src
../installation/python-tools
../../tools
../../.
../../../../src
../../../../tools
import site
"""


def checked(path, digest):
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Digest mismatch: {path.name}")
    return path


def build(python, wheels, native, out):
    profile = json.loads((PROFILE / "profile.json").read_bytes())
    dependencies = json.loads((PROFILE / "wheels.json").read_bytes())
    lock = json.loads((ROOT / "tools/runtime.lock.json").read_bytes())
    dependencies.update(lock["wheels"])
    seen = set()

    with ZipFile(out, "w") as target:

        def add(name, data):
            path = PurePosixPath(name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or ":" in name
                or "\\" in name
                or name.casefold() in seen
                or path.suffix.lower() in {".pyc", ".pdb"}
            ):
                raise ValueError(name)
            seen.add(name.casefold())
            target.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)

        with ZipFile(checked(python, profile["python_sha256"])) as z:
            for n in sorted(z.namelist()):
                if not n.endswith("/"):
                    add("py/" + n, PTH if n == "python312._pth" else z.read(n))
        for filename, digest in sorted(dependencies.items()):
            with ZipFile(checked(wheels / filename, digest)) as z:
                # Keep installed-file checks accurate for transformed or omitted wheel entries.
                records = {}
                for n in sorted(z.namelist()):
                    if n.endswith("/") or n.lower().endswith((".ipdb", ".iobj", ".pdb")):
                        continue
                    if n.endswith(".dist-info/RECORD"):
                        record = n
                        continue
                    data = z.read(n)
                    if n == "UnityPy/export/AudioClipConverter.py":
                        # Same lazy optional import as ArkRogue's portable distribution.
                        source = data.decode("utf8").replace("\r\n", "\n")
                        imp = "\nimport fmod_toolkit\n"
                        call = "    return fmod_toolkit.raw_to_wav("
                        if source.count(imp) != 1 or source.count(call) != 1:
                            raise ValueError("Unexpected UnityPy audio exporter")
                        data = (
                            source.replace(imp, "\n")
                            .replace(call, "    import fmod_toolkit\n\n" + call)
                            .encode()
                        )
                    add("installation/python-tools/" + n, data)
                    digest64 = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
                    records[n] = ("sha256=" + digest64, str(len(data)))
                rows = StringIO()
                writer = csv.writer(rows, lineterminator="\n")
                for n in sorted(records):
                    writer.writerow((n, *records[n]))
                writer.writerow((record, "", ""))
                add("installation/python-tools/" + record, rows.getvalue().encode())
        for n in ("player/ArkRoguePlayer.exe", "lz4ak-native/lz4ak_native.dll"):
            add("installation/" + n, checked(native / n, lock["native"][n]).read_bytes())
    print(sha256(out.read_bytes()).hexdigest())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for option in ("python", "wheels", "native", "out"):
        p.add_argument("--" + option, required=True, type=Path)
    build(**vars(p.parse_args()))
