"""Executable smoke tour with no remote model and no dependency on a user workspace."""

from pathlib import Path
from tempfile import TemporaryDirectory

from .briefing import Briefing
from .project import Project


def tour() -> dict:
    with TemporaryDirectory(prefix="relay-tour-") as folder:
        root = Path(folder) / "sample"
        root.mkdir()
        file = root / "guide.md"
        file.write_text("# QA\n## Network\nUse a local stub only.\n\n## Style\nTabs\n")
        project = Project(root, state=Path(folder) / "private", env="ci")
        book = project.book
        book.put("verify", "python -m unittest", expected=0)
        before = book.search("unittest")

        def record_policy(rev):
            data = project.evidence.preview("guide.md", heading=["QA", "Network"])
            book.put("network", data["preview"], expected=rev, evidence=data["token"])
            book.connect("verify", "network", expected=rev)
            ticket = book.prepare(["verify"])
            return book.publish("build", ["verify"], token=ticket["token"], expected=rev)

        rev = record_policy(0)
        after = book.search("unittest")
        question = ["Which command verifies this build?"]
        preview = Briefing(project, question, {"build": rev}).preview()
        file.write_text(file.read_text().replace("Tabs", "Spaces"))
        unaffected = len(book.resolve({"build": rev}))
        file.write_text(
            file.read_text().replace("Use a local stub only.", "Disconnect external services.")
        )
        try:
            book.resolve({"build": rev})
        except ValueError:
            paused = True
        else:
            raise RuntimeError("来源修改后交接仍可用")
        current = record_policy(rev)
        final = book.resolve({"build": current})
        return dict(
            first_search=[v["key"] for v in before],
            with_dependencies=[v["key"] for v in after],
            approved=preview["catalog"],
            after_unrelated_change=unaffected,
            after_policy_change="blocked" if paused else "unexpected",
            restored=f"build@{current}",
            final_versions={v["key"]: v["rev"] for v in final},
            model_calls=0,
        )
