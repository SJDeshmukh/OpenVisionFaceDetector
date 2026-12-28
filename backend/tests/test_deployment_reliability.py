from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "setup_aws.sh"
DB_FACTORY = ROOT / "backend" / "db_factory.py"


def test_setup_script_is_valid_bash():
    result = subprocess.run(
        ["bash", "-n", str(SETUP)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_cloudfront_api_origin_tls_is_installed_and_verified():
    source = SETUP.read_text(encoding="utf-8")

    assert "server_name ${DEPLOY_DOMAIN} www.${DEPLOY_DOMAIN} ${API_ORIGIN_DOMAIN};" in source
    assert 'certbot --nginx -d "$API_ORIGIN_DOMAIN"' in source
    assert 'wait_for_url "https://${API_ORIGIN_DOMAIN}/api/health"' in source
    assert 'if [ "$ACTION" = "repair-api-tls" ]; then' in source


def test_backend_startup_is_not_coupled_to_whatsapp_gateway():
    source = SETUP.read_text(encoding="utf-8")
    backend_unit = source.split(
        "sudo tee /etc/systemd/system/openvision-backend.service",
        1,
    )[1].split("sudo tee /etc/systemd/system/openvision-celery.service", 1)[0]

    assert "${WHATSAPP_SERVICE}" not in backend_unit
    assert "--threads 192" not in backend_unit
    assert "gunicorn_config.py" in backend_unit
    assert "scripts/schema_control.py verify" in backend_unit


def test_face_worker_supervisor_is_installed_with_narrow_service_permissions():
    source = SETUP.read_text(encoding="utf-8")

    assert "openvision-face-worker-supervisor.service" in source
    assert "backend/scripts/face_worker_supervisor.py" in source
    assert "FACE_WORKER_MODE" in source
    assert "FACE_WORKER_IDLE_SECONDS" in source
    assert (
        "NOPASSWD: %s start openvision-celery.service, "
        "%s stop openvision-celery.service"
    ) in source
    assert "sudo systemctl disable openvision-celery" in source
    assert "TimeoutStopSec=600" in source


def test_deployment_adopts_upgrades_and_verifies_database_before_restart():
    source = SETUP.read_text(encoding="utf-8")

    bootstrap = source.index('python -c "from database.bootstrap import bootstrap_db; bootstrap_db()"')
    upgrade = source.index("python scripts/schema_control.py upgrade --adopt-existing")
    verify = source.index("python scripts/schema_control.py verify")
    service_install = source.index("Installing application-scoped systemd services")

    assert bootstrap < upgrade < verify < service_install
    assert source.count("scripts/schema_control.py verify") >= 5
    assert 'env_set OPENVISION_RUNTIME_BOOTSTRAP "0"' in source


def test_bare_setup_preserves_the_installed_database_name():
    source = SETUP.read_text(encoding="utf-8")

    assert 'APP_DB_NAME="${POSTGRES_DB_NAME:-}"' in source
    assert 'APP_DB_NAME="${EXISTING_DATABASE_URL##*/}"' in source
    assert 'env_set POSTGRES_DB_NAME "$APP_DB_NAME"' in source
    assert 'dbname=${APP_DB_NAME}' in source
    assert '/${APP_DB_NAME}"' in source

    # A setup rerun must not silently replace the database selected by the
    # installed backend with the historical face_detection default.
    assert (
        'DATABASE_URL "postgresql://openvision_app:${DB_PASSWORD}'
        '@127.0.0.1:${PGBOUNCER_PORT}/face_detection"'
    ) not in source


def test_setup_transfers_restored_database_objects_to_application_role():
    source = SETUP.read_text(encoding="utf-8")

    assert "repair_postgres_object_ownership()" in source
    assert source.count("repair_postgres_object_ownership") >= 3
    assert "ALTER SCHEMA public OWNER TO openvision_app" in source
    assert "ALTER FUNCTION %s OWNER TO openvision_app" in source
    assert "ALTER PROCEDURE %s OWNER TO openvision_app" in source
    assert "ALTER %s %I.%I OWNER TO openvision_app" in source
    assert "extension_dependency.deptype = 'e'" in source
    assert "pg_get_userbyid(c.relowner) <> 'openvision_app'" in source
    assert "pg_get_userbyid(routine.proowner) <> 'openvision_app'" in source


def test_postgres_schema_queries_recover_with_savepoints():
    source = DB_FACTORY.read_text(encoding="utf-8")
    schema_loop = source.split(
        "for query_index, q in enumerate(queries):",
        1,
    )[1].split("# --- Migrations:", 1)[0]

    assert 'savepoint = f"schema_query_{query_index}"' in schema_loop
    assert 'cur.execute(f"SAVEPOINT {savepoint}")' in schema_loop
    assert 'cur.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")' in schema_loop
    assert "conn.rollback()" in schema_loop
    assert "conn.commit()" in schema_loop
