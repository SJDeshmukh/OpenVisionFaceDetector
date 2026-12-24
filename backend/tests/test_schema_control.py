from pathlib import Path
import ast


BACKEND = Path(__file__).resolve().parents[1]
VERSIONS = BACKEND / "alembic" / "versions"


def _revision_metadata(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                values[target.id] = ast.literal_eval(node.value)
    return values


def test_alembic_history_has_one_head_and_no_broken_links():
    revisions = [_revision_metadata(path) for path in VERSIONS.glob("*.py")]
    ids = {item["revision"] for item in revisions}
    parents = {item["down_revision"] for item in revisions if item["down_revision"]}

    assert parents.issubset(ids)
    assert ids - parents == {"d42f6a8c1e90"}


def test_schema_control_never_logs_database_credentials():
    source = (BACKEND / "scripts" / "schema_control.py").read_text(encoding="utf-8")

    assert "print(_database_url" not in source
    assert "--adopt-existing" in source
    assert "ADOPTION_TABLES" in source
