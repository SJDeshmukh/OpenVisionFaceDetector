import ast
from pathlib import Path


def _wrapper_class():
    source_path = Path(__file__).resolve().parents[1] / "db_factory.py"
    module = ast.parse(source_path.read_text(encoding="utf-8"))
    node = next(
        item for item in module.body
        if isinstance(item, ast.ClassDef) and item.name == "PostgresCursorWrapper"
    )
    namespace = {"re": __import__("re"), "logger": __import__("logging").getLogger(__name__)}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source_path), "exec"), namespace)
    return namespace["PostgresCursorWrapper"]


def test_description_is_forwarded_from_psycopg_cursor():
    class FakeCursor:
        description = [("id",), ("name",)]

    wrapped = _wrapper_class()(FakeCursor())

    assert wrapped.description == [("id",), ("name",)]


class FakeInsertCursor:
    description = None

    def __init__(self, rows):
        self.rows = list(rows)
        self.executed_sql = None
        self.executed_params = None
        self.rowcount = 1

    def execute(self, sql, params):
        self.executed_sql = sql
        self.executed_params = params

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


def test_explicit_returning_result_is_left_for_the_caller():
    raw = FakeInsertCursor([(41, 7)])
    wrapped = _wrapper_class()(raw)

    wrapped.execute(
        "INSERT INTO faces(name) VALUES (?) RETURNING id, display_id",
        ("Sudhanshu",),
    )

    assert wrapped.fetchone() == (41, 7)
    assert wrapped.lastrowid is None


def test_implicit_returning_is_consumed_for_lastrowid_compatibility():
    raw = FakeInsertCursor([(41,)])
    wrapped = _wrapper_class()(raw)

    wrapped.execute("INSERT INTO faces(name) VALUES (?)", ("Sudhanshu",))

    assert raw.executed_sql.endswith(" RETURNING id")
    assert wrapped.lastrowid == 41


def test_insert_does_not_add_returning_id_for_hash_keyed_face_challenge():
    raw = FakeInsertCursor([])
    wrapped = _wrapper_class()(raw)

    wrapped.execute(
        """INSERT INTO parent_face_challenges
           (challenge_hash, vendor_id, parent_id, purpose, action, expires_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        ("hash", 9, 146, "enrollment", "move_closer", "2026-11-30T05:31:34+00:00"),
    )

    assert "RETURNING id" not in raw.executed_sql
    assert wrapped.lastrowid is None


def test_like_wildcard_is_passed_as_a_parameter():
    raw = FakeInsertCursor([])
    wrapped = _wrapper_class()(raw)

    wrapped.execute(
        "SELECT id FROM person_embeddings WHERE vendor_id = ? AND source LIKE ?",
        (9, "bulk_aug:%"),
    )

    assert raw.executed_sql == (
        "SELECT id FROM person_embeddings WHERE vendor_id = %s AND source LIKE %s"
    )
    assert raw.executed_params == (9, "bulk_aug:%")
