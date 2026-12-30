"""Pin public problem statements, pristine target sources and upstream tests separately."""

import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

from .judge import CASES, HERE, check

REV = "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
PARQUET = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"
DEFAULT = HERE.parent / ".cache" / "repair"


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def verify(path, expected):
    if digest(path.read_bytes()) != expected:
        raise ValueError(f"hash mismatch for {path.name}")


def fetch(url, path, expected):
    if not path.exists():
        subprocess.run(
            ["curl", "-fsSL", "--retry", "2", "--max-time", "90", url, "-o", str(path)], check=True
        )
    verify(path, expected)


def inputs(root, rows):
    source = root / "sources"
    source.mkdir(parents=True, exist_ok=True)
    for c in CASES:
        name = c["id"]
        row = next(r for r in rows if r["instance_id"] == name)
        if (
            row["base_commit"] != c["base"]
            or digest(row["problem_statement"].encode()) != c["issue_sha"]
            or digest(row["test_patch"].encode()) != c["tests_sha"]
        ):
            raise ValueError("wrong public input")
        for k, field in (("fail", "FAIL_TO_PASS"), ("keep", "PASS_TO_PASS")):
            if not set(c[k]) <= set(json.loads(row[field])):
                raise ValueError("test outside official split")
        archive = source / (name + ".tar.gz")
        fetch(
            f"https://codeload.github.com/{c['repo']}/tar.gz/{c['base']}", archive, c["archive_sha"]
        )
        (source / (name + ".issue")).write_bytes(row["problem_statement"].encode())
        (source / (name + ".test")).write_bytes(row["test_patch"].encode())


def extract(root, c, dst):
    # Only normal files. No archive permissions, links or build scripts are applied.
    source = root / "sources"
    name = c["id"]
    archive = source / (name + ".tar.gz")
    verify(archive, c["archive_sha"])
    verify(source / (name + ".test"), c["tests_sha"])
    dst.mkdir(parents=True)
    with tarfile.open(archive) as archive_file:
        for entry in archive_file:
            if not entry.isfile():
                continue
            parts = Path(entry.name).parts[1:]
            if not parts or ".." in parts or Path(entry.name).is_absolute():
                raise ValueError("invalid archive path")
            file = dst.joinpath(*parts)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(archive_file.extractfile(entry).read())
    subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "-"],
        cwd=dst,
        check=True,
        input=(source / (name + ".test")).read_bytes(),
    )
    if c["repo"] == "pytest-dev/pytest":
        # Git archives omit setuptools-scm's generated version module.
        shutil.copyfile(
            root / "py39/lib/python3.9/site-packages/_pytest/_version.py",
            dst / "src/_pytest/_version.py",
        )
    verify(dst / c["target"], c["source_sha"])


def precheck(root, c):
    import tempfile

    with tempfile.TemporaryDirectory(dir="/private/tmp") as temp:
        folder = Path(temp) / "code"
        extract(root, c, folder)
        result = check(c, folder, root / "py39")
        if (
            result["exit"] != 1
            or any(result["tests"][t] != "FAILED" for t in c["fail"])
            or any(result["tests"][t] != "PASSED" for t in c["keep"])
        ):
            raise ValueError(f"baseline not reproduced for {c['id']}: {result}")
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=DEFAULT)
    parser.add_argument("--mirror", action="store_true")
    a = parser.parse_args()
    import pyarrow.parquet as pq

    root = a.root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = root / "verified.parquet"
    host = "hf-mirror.com" if a.mirror else "huggingface.co"
    fetch(
        f"https://{host}/datasets/princeton-nlp/SWE-bench_Verified/resolve/{REV}/data/test-00000-of-00001.parquet",
        dest,
        PARQUET,
    )
    rows = pq.read_table(
        dest,
        columns=[
            "instance_id",
            "base_commit",
            "problem_statement",
            "test_patch",
            "FAIL_TO_PASS",
            "PASS_TO_PASS",
        ],
    ).to_pylist()
    inputs(root, rows)
    for c in CASES:
        print(c["id"], precheck(root, c))


if __name__ == "__main__":
    main()
