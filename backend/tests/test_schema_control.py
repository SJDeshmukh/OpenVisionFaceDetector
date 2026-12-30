from pathlib import Path
import ast
import re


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
    assert ids - parents == {"ba61f2d947e3"}


def test_post_adoption_capacity_migration_preserves_bootstrap_columns():
    source = (
        VERSIONS / "e84f6b7c2a10_add_academic_capacity_limits.py"
    ).read_text(encoding="utf-8")

    assert source.count("ADD COLUMN IF NOT EXISTS") == 3


def test_face_visualization_migration_adopts_bootstrap_created_table():
    source = (VERSIONS / "c71e9b4a2f30_add_face_visualization_jobs.py").read_text(
        encoding="utf-8"
    )

    assert "CREATE TABLE IF NOT EXISTS face_visualization_jobs" in source
    assert "CREATE INDEX IF NOT EXISTS idx_face_visualization_status" in source


def test_schema_control_never_logs_database_credentials():
    source = (BACKEND / "scripts" / "schema_control.py").read_text(encoding="utf-8")

    assert "print(_database_url" not in source
    assert "--adopt-existing" in source
    assert "ADOPTION_TABLES" in source


def test_startup_verify_applies_pending_revisions_automatically():
    source = (BACKEND / "scripts" / "schema_control.py").read_text(encoding="utf-8")
    bootstrap = (BACKEND / "database" / "bootstrap.py").read_text(encoding="utf-8")
    app = (BACKEND / "app.py").read_text(encoding="utf-8")

    assert "upgrade(adopt_existing=True)" in source
    assert "def ensure_versioned_postgres_schema()" in bootstrap
    assert "ensure_versioned_postgres_schema()" in app
    assert app.index("bootstrap_db()") < app.index("ensure_versioned_postgres_schema()")
    assert app.index("ensure_versioned_postgres_schema()") < app.index("start_background_tasks(app)")


def test_startup_migration_failure_is_diagnosable_without_credentials():
    source = (BACKEND / "database" / "bootstrap.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    helper = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_safe_schema_failure_summary"
    )
    namespace = {"re": re}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), "bootstrap.py", "exec"), namespace)

    assert "_safe_schema_failure_summary(result.stderr)" in source
    assert "schema startup upgrade failed: %s" in source
    assert "Do not echo subprocess stderr" not in source
    summary = namespace["_safe_schema_failure_summary"](
        "sqlalchemy.exc.ProgrammingError: (psycopg2.errors.DuplicateTable) relation already exists\n"
        "(Background on this error at: https://sqlalche.me/e/20/f405)"
    )
    assert "DuplicateTable" in summary
    assert "Background on this error" not in summary
