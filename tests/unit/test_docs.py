import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sanic import Sanic

from testbench_defect_service import docs


@pytest.mark.unit
def test_docs_blueprint_serves_swagger_ui_routes() -> None:
    app = Sanic("test_docs_routes")
    app.blueprint(docs.docs_router)
    app.router.finalize()

    paths = {"/" + route.path for route in app.router.routes}
    assert {"/docs", "/docs/swagger", "/docs/openapi.json", "/docs/swagger-config"} <= paths


@pytest.mark.unit
def test_swagger_page_is_rendered_with_title() -> None:
    response = asyncio.run(docs.swagger_ui(MagicMock()))

    assert response.status == 200
    assert response.body is not None
    assert response.content_type is not None
    assert response.content_type.startswith("text/html")
    body = response.body.decode()
    assert "<title>OpenAPI Swagger</title>" in body
    assert "__HTML_TITLE__" not in body
    assert "/static/swagger-ui/swagger-initializer.js" in body


@pytest.mark.unit
def test_openapi_spec_is_served_from_bundled_file() -> None:
    response = asyncio.run(docs.openapi_spec(MagicMock()))

    assert response.status == 200
    assert response.body == docs.OPENAPI_SPEC_PATH.read_bytes()


@pytest.mark.unit
def test_swagger_config_matches_previous_defaults() -> None:
    response = asyncio.run(docs.swagger_config(MagicMock()))

    assert response.body is not None
    assert json.loads(response.body) == {
        "apisSorter": "alpha",
        "operationsSorter": "alpha",
        "docExpansion": "full",
    }


@pytest.mark.unit
def test_app_never_loads_sanic_ext(tmp_path: Path) -> None:
    # A sanic-ext left in the environment must not be attached on startup: a frozen build
    # bundles its modules without the openapi/ui files and then fails to serve.
    from sanic.application.ext import setup_ext  # noqa: PLC0415

    from testbench_defect_service.app import create_app  # noqa: PLC0415
    from testbench_defect_service.config import AppConfig  # noqa: PLC0415

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[testbench-defect-service]\n"
        "[testbench-defect-service.client_config]\n"
        f"defects_path = '{tmp_path.as_posix()}'\n"
        "control_fields = {}\n",
        encoding="utf-8",
    )
    app = create_app("test_no_sanic_ext", AppConfig(config_path=config_path))
    setup_ext(app)

    assert app.config.AUTO_EXTEND is False
    assert getattr(app, "_ext", None) is None
