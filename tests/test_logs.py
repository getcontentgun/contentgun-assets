import base64
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from app.config import ROOT_DIR, Settings
from app.logs import JsonFormatter, log_handler
from app.request_id import RequestIdFilter, request_id_var
from logs import JsonFormatter as RemoteJsonFormatter
from tests.conftest import ACME, KEEP_KEY, bearer, image_base64, tenant_auth

FIELDS = {"time", "level", "logger", "msg"}
PNG = base64.b64decode(image_base64())


def record(message: str = "Rendered %s", args: tuple = ("demo/card",), exc_info=None):
    return logging.LogRecord("app.example", logging.INFO, __file__, 1, message, args, exc_info)


def failed_record():
    try:
        raise ValueError("broken")
    except ValueError:
        return record("first\nsecond", (), sys.exc_info())


def test_a_json_line_holds_the_fields_of_every_line():
    entry = record()
    line = json.loads(JsonFormatter().format(entry))
    assert line == {
        "time": line["time"],
        "level": "INFO",
        "logger": "app.example",
        "msg": "Rendered demo/card",
        "request_id": None,
    }
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", line["time"])
    moment = datetime.fromisoformat(line["time"]).timestamp()
    assert moment == pytest.approx(entry.created, abs=0.001)


def test_a_json_line_carries_the_id_of_its_request():
    token = request_id_var.set("0b3f6c2e-1d4a-4f6b-9c8d-7e5f4a3b2c1d")
    try:
        entry = record()
        RequestIdFilter().filter(entry)
    finally:
        request_id_var.reset(token)
    line = json.loads(JsonFormatter().format(entry))
    assert line["request_id"] == "0b3f6c2e-1d4a-4f6b-9c8d-7e5f4a3b2c1d"


def test_line_breaks_and_a_traceback_stay_on_one_line():
    text = JsonFormatter().format(failed_record())
    assert "\n" not in text
    line = json.loads(text)
    assert line["msg"] == "first\nsecond"
    assert line["exception"].startswith("Traceback (most recent call last):")
    assert line["exception"].endswith("ValueError: broken")


def test_a_text_line_keeps_its_form():
    entry = record()
    RequestIdFilter().filter(entry)
    text = log_handler("text").format(entry)
    assert re.fullmatch(
        r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} INFO \[-\] app\.example: Rendered demo/card", text
    )


def test_both_services_write_the_same_fields():
    # mcp/ must not import from app, so the formatter exists twice.
    entry = failed_record()
    service = json.loads(JsonFormatter().format(entry))
    remote = json.loads(RemoteJsonFormatter().format(entry))
    assert service.pop("request_id") is None
    assert service == remote


@pytest.mark.parametrize(
    ("value", "expected"),
    [("json", "json"), (" JSON ", "json"), ("text", "text"), ("", "text"), ("  ", "text")],
)
def test_log_format_is_text_or_json(value, expected):
    assert Settings(log_format=value).log_format == expected


def test_log_format_is_text_by_default(monkeypatch):
    monkeypatch.delenv("LOG_FORMAT")
    assert Settings(_env_file=None).log_format == "text"


def test_any_other_log_format_stops_the_start():
    with pytest.raises(ValidationError, match="log_format"):
        Settings(log_format="xml")


def run_python(code: str, **environ: str) -> subprocess.CompletedProcess:
    """Code in a process of its own, so the logging it sets up stays out of the suite, and so do
    settings of the remote server exported in the shell."""
    inherited = {
        name: value for name, value in os.environ.items() if not name.startswith(("MCP_", "SMTP_"))
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT_DIR,
        env=inherited | environ,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def json_lines(output: str) -> dict[str, dict]:
    """Every line of the output as JSON with the fields of a log line, by logger."""
    lines = [json.loads(text) for text in output.splitlines()]
    for line in lines:
        assert FIELDS <= set(line), line
    return {line["logger"]: line for line in lines}


# The way uvicorn's command line starts the service: uvicorn configures its loggers, then imports
# the app, then writes its first line. The access line is the one uvicorn writes per request.
UNDER_UVICORN = """
import logging
import warnings

import uvicorn

config = uvicorn.Config("app.main:app", log_level="info")
config.load()
logging.getLogger("uvicorn.error").info("Started server process [%d]", 1)
logging.getLogger("uvicorn.access").info(
    '%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "PUT", "/u/acme.up_x.1.signature", "1.1", 201
)
access = logging.getLogger("uvicorn.access").hasHandlers()
logging.getLogger("check").info("access log: %s", access)
warnings.warn("a warning", UserWarning)
"""


def test_under_uvicorn_every_json_line_goes_to_stdout_and_the_access_log_is_off():
    result = run_python(UNDER_UVICORN, LOG_FORMAT="json")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    lines = json_lines(result.stdout)
    assert lines["uvicorn.error"]["msg"] == "Started server process [1]"
    assert lines["uvicorn.error"]["request_id"] is None
    assert lines["check"]["msg"] == "access log: False"
    assert "a warning" in lines["py.warnings"]["msg"]
    assert "app.main" in lines
    assert "/u/" not in result.stdout


def test_under_uvicorn_text_lines_stay_on_stderr_as_they_were():
    result = run_python(UNDER_UVICORN, LOG_FORMAT="text")
    assert result.returncode == 0, result.stderr
    assert "INFO:     Started server process [1]" in result.stderr
    assert re.search(r"^\S+ \S+ INFO \[-\] check: access log: True$", result.stderr, re.M)
    assert re.search(r"^\S+ \S+ WARNING \[-\] app\.main: Debug routes", result.stderr, re.M)


# main() of the remote server, with uvicorn.run standing in for the server: it configures
# uvicorn's loggers as the real one does, then writes uvicorn's first line and an access line.
REMOTE_MAIN = """
import logging
import sys

sys.path.insert(0, "mcp")

import uvicorn

import remote_server


def run(app, **settings):
    uvicorn.Config(app, **settings)
    logging.getLogger("uvicorn.error").info("Started server process [%d]", 1)
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", "/login?txn=secret-txn", "1.1", 200
    )
    access = logging.getLogger("uvicorn.access").hasHandlers()
    logging.getLogger("check").info("access log: %s", access)


uvicorn.run = run
remote_server.main([])
"""

REMOTE_ENVIRONMENT = {
    "MCP_PUBLIC_URL": "http://localhost:8020",
    "MCP_SECRET": "s" * 40,
    "ASSETS_BASE_URL": "http://127.0.0.1:9",
    "INTERNAL_KEY": "k" * 40,
    "TENANTS_FILE": "",
    "MCP_EMAILS": "team@acme.example",
    "MCP_MAIL": "console",
    "MAIL_FROM": "",
    "ASSETS_TIMEOUT_S": "",
}


def test_the_remote_server_writes_every_line_as_json_to_stdout():
    result = run_python(REMOTE_MAIN, **REMOTE_ENVIRONMENT, LOG_FORMAT="json")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    lines = json_lines(result.stdout)
    assert lines["uvicorn.error"]["msg"] == "Started server process [1]"
    assert lines["check"]["msg"] == "access log: False"
    assert lines["remote_server"]["msg"].startswith("Serving http://localhost:8020")
    assert "secret-txn" not in result.stdout


def test_the_remote_server_writes_text_lines_to_stderr():
    result = run_python(REMOTE_MAIN, **REMOTE_ENVIRONMENT, LOG_FORMAT="text")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert re.search(
        r"^\S+ \S+ INFO remote_server: Serving http://localhost:8020", result.stderr, re.M
    )
    assert "INFO:     Started server process [1]" in result.stderr
    assert "secret-txn" not in result.stderr


async def test_uploads_and_stored_results_leave_no_path_in_the_log(
    storage_client, storage_app, caplog
):
    caplog.set_level(logging.DEBUG)
    ticket = await storage_client.post("/v1/uploads", headers=tenant_auth(ACME))
    upload = urlsplit(ticket.json()["upload_url"]).path
    assert (await storage_client.put(upload, content=PNG)).status_code == 201
    assert (await storage_client.put(upload, content=PNG)).status_code == 409
    assert (await storage_client.put(f"{upload}x", content=PNG)).status_code == 403
    saved = await storage_app.state.files.save_output(
        ACME, "demo-card_4x5_abcdef12.png", PNG, "image/png"
    )
    output = urlsplit(saved.url).path
    assert (await storage_client.get(output)).status_code == 200
    assert (await storage_client.head(output)).status_code == 200
    kept = await storage_client.post(
        "/v1/files/keep",
        headers=bearer(KEEP_KEY) | {"X-Contentgun-Tenant": ACME},
        json={"url": saved.url, "until": saved.expires_at + 86_400},
    )
    assert (await storage_client.get(urlsplit(kept.json()["url"]).path)).status_code == 200
    logged = [entry.getMessage() for entry in caplog.records]
    assert any("Upload received" in line for line in logged)
    assert any("File kept" in line for line in logged)
    secrets = ("/u/", "/o/", "/p/", upload.split("/")[-1], output.split("/")[-2], KEEP_KEY)
    for line in logged:
        for secret in secrets:
            assert secret not in line, line
