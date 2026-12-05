"""pytest 夹具：每个测试用独立临时 SQLite，并覆盖 get_db 依赖。"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401  确保模型已注册到 Base
from app.database import Base
from app.main import app
from app.database import get_db


@pytest.fixture()
def client():
    tmpdir = tempfile.mkdtemp(prefix="kanhe-test-")
    db_url = f"sqlite:///{os.path.join(tmpdir, 'test.db')}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)

    def _override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as c:
        c._testing_session = TestingSession  # 测试里可直接开会话做断言
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


def make_manuscript(client, title, paragraphs, footnotes, ms_id=None):
    payload = {"title": title, "paragraphs": paragraphs, "footnotes": footnotes}
    if ms_id is not None:
        payload["id"] = ms_id
    r = client.post("/manuscripts", json=payload)
    assert r.status_code == 201, r.text
    return r.json()
