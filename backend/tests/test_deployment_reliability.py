from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "setup_aws.sh"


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
