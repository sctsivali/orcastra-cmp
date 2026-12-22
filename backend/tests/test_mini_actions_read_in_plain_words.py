"""Every event Mini records reaches the activity log, so each one needs a readable name."""

import ast
from pathlib import Path

from app.services.task_journal.vocabulary import ACTION_DESCRIPTIONS

MINI = Path(__file__).resolve().parents[1] / "app" / "editions" / "mini"


def _recorded_actions() -> set:
    """The strings that can reach `security_event` or `log_activity`, through a local name too."""
    found = set()
    for path in MINI.rglob("*.py"):
        tree = ast.parse(path.read_text())
        values = [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "action" for target in node.targets)
        ]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in ("security_event", "log_activity"):
                values += node.args[:1] + [word.value for word in node.keywords if word.arg == "action"]
        for value in values:
            found |= {
                part.value for part in ast.walk(value)
                if isinstance(part, ast.Constant) and isinstance(part.value, str) and "." in part.value
            }
    return found


def test_every_mini_action_has_wording() -> None:
    actions = _recorded_actions()
    assert {"identity.revoke", "identity.update", "auth.cert_login"} <= actions
    assert sorted(actions - set(ACTION_DESCRIPTIONS)) == []
