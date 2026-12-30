"""Public Python entry points. Local calls never construct a paid model implicitly."""

from pathlib import Path

from .briefing import Briefing, Topic
from .coding import Approval, Assistant, Recall, for_model
from .dispatch import Outcome
from .limits import Limits, Run, Stopped
from .materials import PinnedContext, ShellRules, load_records
from .privacy import encode, require_safe
from .project import Project
from .provider import Model, OpenAIModel, ProviderError
from .team import plan_document, team, validate_plan

__all__ = [
    "Limits",
    "OpenAIModel",
    "ProviderError",
    "Recall",
    "RepoRelay",
    "Run",
    "Stopped",
    "Topic",
]


class RepoRelay:
    """Bind a single workspace. A supplied model is owned and closed by the caller."""

    def __init__(
        self,
        root: Path | str,
        *,
        profile: str = "dev",
        env: str = "local",
        state: Path | None = None,
        model: Model | None = None,
    ):
        self.project = Project(Path(root), profile, env, state=state)
        self._model = model

    def _online(self) -> Model:
        if self._model is None:
            raise ValueError("需要显式提供模型客户端")
        return self._model

    def _pin(self, groups: dict[str, int] | None) -> PinnedContext | None:
        return PinnedContext(self.project, groups) if groups is not None else None

    def brief(
        self, query: str, *, limit: int = 5, budget: int = 4000, literal: bool = False
    ) -> list[dict]:
        """Search one partition and return selected text, keys and revisions."""
        require_safe(query)
        with self.project.evidence.batch():
            items = self.project.book.search(query, limit=limit, budget=budget, literal=literal)
        result = [for_model(row) for row in items]
        require_safe(result)
        return result

    def handoff(self, groups: dict[str, int], *, budget: int = 6000) -> list[dict]:
        """Read all members of explicitly pinned groups or fail without partial output."""
        return load_records(self.project, groups, budget)

    def preview(
        self, questions: list[str], groups: dict[str, int], *, topic: Topic | None = None
    ) -> dict:
        return Briefing(self.project, questions, groups, topic=topic or Topic()).preview()

    async def ask(
        self,
        questions: list[str],
        groups: dict[str, int],
        *,
        confirmation: str,
        topic: Topic | None = None,
        run: Run | None = None,
    ) -> dict:
        """Rebuild the preview and bind the previous confirmation before any outbound call."""
        query = Briefing(self.project, questions, groups, topic=topic or Topic())
        if confirmation != query.token:
            raise Stopped("preview_changed")
        return await query.answer(self._online(), run or Run(), confirmation)

    async def chat(
        self,
        question: str,
        *,
        groups: dict[str, int] | None = None,
        session: str | None = None,
        recall: bool | Recall = False,
        run: Run | None = None,
    ) -> str:
        """Read-only chat. Writing requires an explicit approval callback on execute()."""
        agent = Assistant(
            self.project, self._online(), run or Run(), pinned=self._pin(groups), recall=recall
        )
        return await agent.chat(question, session=session)

    async def plan(
        self, goal: str, *, groups: dict[str, int] | None = None, run: Run | None = None
    ) -> dict:
        return await plan_document(goal, self._online(), run or Run(), self._pin(groups))

    async def execute(
        self,
        document: dict,
        *,
        groups: dict[str, int] | None = None,
        approve: Approval | None = None,
        shell_rules: ShellRules | None = None,
        recall: bool | Recall = False,
        run: Run | None = None,
        parallel: int = 3,
        review: bool = False,
        rework: int = 0,
        subplan: bool = False,
    ) -> dict[str, Outcome]:
        """Re-validate an inspected plan. Each effect requires an independent decision.

        shell_rules maps exact commands to (published group, revision). When supplied,
        only listed shell commands can reach approval. It is never read from the plan.
        """
        pins = self._pin(groups)
        graph = validate_plan(encode(document), pins)
        agent = Assistant(
            self.project,
            self._online(),
            run or Run(),
            approve=approve,
            pinned=pins,
            shell_rules=shell_rules,
            recall=recall,
        )
        return await team(
            agent, graph, parallel=parallel, review=review, rework=rework, subplan=subplan
        )
