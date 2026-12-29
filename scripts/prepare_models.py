"""Explicitly fetch two pinned, public English examples. Never read provider credentials."""

import hashlib
import os
import tempfile
import urllib.request
from pathlib import Path

ARTIFACTS = {
    "bi": (
        "all-MiniLM-L6-v2",
        "afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1",
        "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0",
    ),
    "cross": (
        "ms-marco-MiniLM-L-6-v2",
        "e9d8ebf845c413e981c175bfe49a3bfa9b3dcce2a3ba54875ee5df5a58639fbe",
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    ),
}


def install(target, url, expected):
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Different file already exists: {target.name}")
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        part = Path(tmp) / target.name
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read(26_000_000)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Model checksum failed")
        part.write_bytes(data)
        part.replace(target)


def main():
    base = Path(os.environ.get("REPORELAY_MODELS", Path.home() / ".cache/reporelay/models"))
    for name, (repo, weights, tokens) in ARTIFACTS.items():
        folder = base / name
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        url = f"https://modelscope.cn/models/Xenova/{repo}/resolve/master/"
        install(folder / "model.onnx", url + "onnx/model_quantized.onnx", weights)
        install(folder / "tokenizer.json", url + "tokenizer.json", tokens)
        if name == "bi" and not (folder / "ranking.json").exists():
            (folder / "ranking.json").write_text(
                '{"query_prefix":"","passage_prefix":"","max_tokens":256}\n'
            )
        print(name, "weights and tokenizer verified")


if __name__ == "__main__":
    main()
