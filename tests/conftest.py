from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.container import Container
from app.core.config import load_settings

PACK_ID = "uk-under16-social-media-ban"


@pytest.fixture
def settings():
    return load_settings(env="test", environ={})


@pytest.fixture
def container(settings):
    return Container(settings)


@pytest.fixture
def pack(container):
    return container.packs[PACK_ID]


@pytest.fixture
def client(container):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(container=container)) as c:
        yield c
