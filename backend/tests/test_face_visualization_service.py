from pathlib import Path
import sys
import types

import pytest


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if "utils" not in sys.modules:
    utils_stub = types.ModuleType("utils")
    utils_stub.get_db_connection = lambda: None
    sys.modules["utils"] = utils_stub

from services.face_visualization_service import artifact_path, remove_visualizations


def test_artifact_paths_are_tenant_scoped_and_allowlisted(monkeypatch, tmp_path):
    monkeypatch.setenv("FACE_VISUALIZATION_DIR", str(tmp_path))
    path = artifact_path(12, 34, "three_d")
    assert path == tmp_path / "12" / "34" / "three_d.jpg"
    assert tmp_path.resolve() in path.parents
    with pytest.raises(ValueError, match="Unsupported"):
        artifact_path(12, 34, "../../secret")


def test_remove_visualizations_removes_only_requested_profile(monkeypatch, tmp_path):
    monkeypatch.setenv("FACE_VISUALIZATION_DIR", str(tmp_path))
    target = tmp_path / "12" / "34"
    neighbor = tmp_path / "12" / "35"
    target.mkdir(parents=True)
    neighbor.mkdir(parents=True)
    (target / "three_d.jpg").write_bytes(b"visual")
    (neighbor / "three_d.jpg").write_bytes(b"keep")

    remove_visualizations(12, 34)

    assert not target.exists()
    assert (neighbor / "three_d.jpg").read_bytes() == b"keep"
