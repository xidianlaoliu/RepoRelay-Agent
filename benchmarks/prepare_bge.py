"""Install only the two checksum-pinned BGE assets into a local benchmark cache."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path
from urllib.request import urlopen

MODEL_ID = "Xenova/bge-small-zh-v1.5"
REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
CACHE = Path(__file__).resolve().parent / ".cache" / "bge"
# LocalRanker expects both files in one directory. Their original distribution paths differ.
ASSETS = {
    "model.onnx": (
        "onnx/model_quantized.onnx",
        "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    ),
}
CONFIG = {
    "query_prefix": "为这个句子生成表示以用于检索相关文章：",
    "passage_prefix": "",
    "max_tokens": 512,
    "batch_size": 16,
    "pooling": "cls",
}


def check() -> None:
    for name, (_, expected) in ASSETS.items():
        path = CACHE / name
        if not path.is_file():
            raise FileNotFoundError("Run python -m benchmarks.prepare_bge first")
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Unexpected SHA-256 for {name}")
    if json.loads((CACHE / "ranking.json").read_text(encoding="utf-8")) != CONFIG:
        raise ValueError("BGE ranking.json changed; run python -m benchmarks.prepare_bge")


def prepare(source: Path | None = None) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        for name, (remote, expected) in ASSETS.items():
            if source:
                data = (source / remote).read_bytes()
            elif (CACHE / name).is_file():
                data = (CACHE / name).read_bytes()
            else:
                url = f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/{remote}"
                with urlopen(url, timeout=90) as response:
                    data = response.read(26_000_000)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(f"Unexpected SHA-256 for {remote}")
            (Path(tmp) / name).write_bytes(data)
        (Path(tmp) / "ranking.json").write_text(
            json.dumps(CONFIG, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )
        for path in Path(tmp).iterdir():
            os.replace(path, CACHE / path.name)
    check()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, help="Local snapshot of the pinned Hugging Face repository"
    )
    prepare(parser.parse_args().source)
    print(f"{MODEL_ID}@{REVISION} · SHA-256 verified")
