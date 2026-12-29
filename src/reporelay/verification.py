"""Check host observations from an edit step. Never run a command here."""

from hashlib import sha256

from .dispatch import EditEvidence, Outcome, Plan, Step
from .limits import Stopped
from .privacy import require_safe
from .workspace import Workspace


def _criteria(step: Step, proof: EditEvidence) -> None:
    if step.changed_files == []:
        if proof.files:
            raise Stopped("command_only_edit")
    elif not proof.files or not set(step.changed_files or ()).issubset(proof.files):
        raise Stopped("missing_file_changes")
    expected = sha256(step.check_command.encode()).hexdigest() if step.check_command else None
    if proof.command_sha256 != expected:
        raise Stopped("missing_final_check")


def _verify_files(workspace: Workspace, files: dict[str, str]) -> None:
    for path, digest in files.items():
        try:
            current = workspace.source(path)
        except (OSError, ValueError):
            raise Stopped("edit_unreadable") from None
        if sha256(current).hexdigest() != digest:
            raise Stopped("edit_changed")


def capture_targets(workspace: Workspace, step: Step) -> dict[str, str | None]:
    """An approved shell call can modify a target before the first replace."""
    baseline = {}
    for path in step.changed_files or ():
        try:
            baseline[path] = sha256(workspace.source(path)).hexdigest()
        except FileNotFoundError:
            baseline[path] = None
        except (OSError, ValueError):
            raise Stopped("edit_unreadable") from None
    return baseline


def verify_edit(
    workspace: Workspace,
    step: Step,
    effects: list[dict],
    *,
    baseline: dict[str, str | None] | None = None,
) -> EditEvidence:
    """Accept only observable net changes and any explicitly required final command."""
    if not effects:
        raise Stopped("no_edit_effect")
    if step.changed_files == [] and len(effects) != 1:
        raise Stopped("command_only_edit")
    before, after = {}, {}
    for effect in effects:
        if effect["tool"] == "shell":
            code = effect.get("exit_code")
            if effect.get("ok") is not True or type(code) is not int or code != 0:
                raise Stopped("command_failed")
            continue
        if effect["tool"] != "replace":
            raise Stopped("unverifiable_effect")
        if effect.get("ok") is not True:
            raise Stopped("effect_failed")
        path = effect["path"]
        if path in after and after[path] != effect["before"]:
            raise Stopped("edit_changed")
        before.setdefault(path, effect["before"])
        after[path] = effect["after"]
    if baseline and any(k in before and before[k] != digest for k, digest in baseline.items()):
        raise Stopped("edit_changed")
    last = effects[-1]
    proof = EditEvidence(
        files={path: digest for path, digest in after.items() if before[path] != digest},
        command_sha256=last.get("command_sha256")
        if step.check_command and last["tool"] == "shell"
        else None,
    )
    require_safe(proof.model_dump())
    _criteria(step, proof)
    _verify_files(workspace, after)
    return proof


def verify_restored(workspace: Workspace, plan: Plan, results: dict[str, Outcome]) -> None:
    """A checkpoint is a historical receipt. Only re-read files, never replay effects."""
    edits = {s.id: s for s in plan.steps if s.role == "edit"}
    files = {}
    # The dispatcher serializes exclusive edits in execution order, not declaration order.
    for key, result in results.items():
        if key in edits and result.status == "ok":
            if result.verification is None:
                raise Stopped("unverified_checkpoint")
            _criteria(edits[key], result.verification)
            files.update(result.verification.files)
    _verify_files(workspace, files)
