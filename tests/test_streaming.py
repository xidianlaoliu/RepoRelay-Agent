import pytest

from reporelay.streaming import StreamPreview


@pytest.fixture(autouse=True)
def synthetic_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "only-for-synthetic-tests")
    monkeypatch.delenv("REPORELAY_PG_DSN", raising=False)
    monkeypatch.delenv("REPORELAY_REDIS_URL", raising=False)


def test_sentences_and_lines_are_released_before_completion():
    rows = []
    preview = StreamPreview(rows.append)
    preview.feed("正在检查")
    assert not rows
    preview.feed("文件。先读")
    assert rows == ["正在检查文件。"]
    preview.feed("源文档\n\n再看测试？")
    assert rows == ["正在检查文件。", "先读源文档", "再看测试？"]
    preview.feed("pending")
    preview.finish()
    preview.finish()
    preview.feed("ignored\n")
    assert len(rows) == 3


@pytest.mark.parametrize(
    "chunks",
    [
        ["only-for-", "synthetic-tests\n"],
        ["前缀", "sk-", "A" * 18 + "\n"],
        ["sk-", "ab", "cd" * 10 + "\n"],
        ["sk-abc\n", "defghijklmnop\n"],
        ["bearer\n", "abcd1234567\n"],
        ["api_", "key:\n", "  ExampleValue\n"],
        ["client_secret", " =\n\n", "  value1234\n"],
        ["postgresql://u:dummy\n", "@localhost/db\n"],
        ["/home/exa", "mple/repo\n"],
    ],
)
def test_unsafe_prefix_disables_later_preview(chunks):
    rows = []
    preview = StreamPreview(rows.append)
    preview.feed("first\n")
    for chunk in chunks:
        preview.feed(chunk)
    preview.feed("later\n")
    assert rows == ["first"]


def test_terminal_control_characters_are_never_written():
    rows = []
    preview = StreamPreview(rows.append)
    preview.feed("ok\x1b[2J\x9b\r\u202e\u200b\u2028\u2029\n")
    assert rows == [r"ok\u001b[2J\u009b\r\u202e\u200b\u2028\u2029"]


def test_overlong_unfinished_input_disables_preview():
    rows = []
    preview = StreamPreview(rows.append)
    preview.feed("x" * 32768)
    preview.feed("more\n")
    assert not rows
