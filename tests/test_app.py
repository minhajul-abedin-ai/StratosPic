import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from PIL import Image

from app import analyze_image, app, db
from models import User
from werkzeug.security import generate_password_hash


def setup_function():
    app.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False,
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
    )
    with app.app_context():
        db.drop_all()
        db.create_all()


def teardown_function():
    with app.app_context():
        db.session.remove()
        db.drop_all()


def test_health_endpoint():
    client = app.test_client()
    response = client.get("/_health")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] == "ok"
    assert payload["environment"] == "test"


def test_rule_based_image_analysis():
    image = Image.new("RGB", (1200, 1200), (230, 80, 60))
    tags = analyze_image(image)

    assert "HD" in tags
    assert "Warm tone" in tags


def test_registration_and_login():
    client = app.test_client()

    register = client.post(
        "/register",
        data={
            "username": "minhajtest",
            "password": "StrongPass123",
            "role": "consumer",
        },
        follow_redirects=False,
    )
    assert register.status_code == 302

    login = client.post(
        "/login",
        data={
            "username": "minhajtest",
            "password": "StrongPass123",
            "role": "consumer",
        },
        follow_redirects=False,
    )
    assert login.status_code == 302
    assert "/feed" in login.headers["Location"]


def test_short_password_is_rejected():
    client = app.test_client()

    response = client.post(
        "/register",
        data={
            "username": "shortpass",
            "password": "123",
            "role": "consumer",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"at least 8 characters" in response.data


def test_creator_can_upload_valid_image():
    with app.app_context():
        user = User(
            username="creator",
            role="creator",
            password=generate_password_hash("StrongPass123"),
        )
        db.session.add(user)
        db.session.commit()

    client = app.test_client()
    client.post(
        "/login",
        data={
            "username": "creator",
            "password": "StrongPass123",
            "role": "creator",
        },
    )

    image = Image.new("RGB", (64, 64), (10, 20, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)

    response = client.post(
        "/upload",
        data={
            "photo": (buffer, "sample.png"),
            "title": "Sample",
            "caption": "Portfolio upload",
        },
        content_type="multipart/form-data",
        follow_redirects=False,
    )

    assert response.status_code == 302


def test_invalid_upload_is_rejected():
    with app.app_context():
        user = User(
            username="creator2",
            role="creator",
            password=generate_password_hash("StrongPass123"),
        )
        db.session.add(user)
        db.session.commit()

    client = app.test_client()
    client.post(
        "/login",
        data={
            "username": "creator2",
            "password": "StrongPass123",
            "role": "creator",
        },
    )

    response = client.post(
        "/upload",
        data={
            "photo": (io.BytesIO(b"not an image"), "payload.jpg"),
            "title": "Invalid",
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"not a valid image" in response.data


def test_missing_title_does_not_write_image(monkeypatch):
    from unittest.mock import Mock
    import app as app_module

    with app.app_context():
        user = User(username="creator_no_title", role="creator",
                    password=generate_password_hash("StrongPass123"))
        db.session.add(user)
        db.session.commit()

    client = app.test_client()
    client.post("/login", data={
        "username": "creator_no_title",
        "password": "StrongPass123",
        "role": "creator",
    })
    store = Mock(return_value="/fake-upload.jpg")
    monkeypatch.setattr(app_module, "_store_image", store)
    image = Image.new("RGB", (8, 8), (90, 20, 30))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    response = client.post("/upload", data={
        "photo": (buffer, "photo.png"), "title": "   ",
    }, content_type="multipart/form-data")
    assert response.status_code == 200
    store.assert_not_called()


def test_production_requires_persistent_database_config():
    import subprocess

    env = os.environ.copy()
    env["APP_ENV"] = "production"
    env["SECRET_KEY"] = "unit-test-secret"
    env.pop("DATABASE_URL", None)
    env.pop("AZURE_POSTGRESQL_CONNECTIONSTRING", None)
    result = subprocess.run(
        [sys.executable, "-c", "import app"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "must be configured in production" in result.stderr


def test_upload_request_byte_limit_returns_413_before_storage(monkeypatch):
    from unittest.mock import Mock

    with app.app_context():
        user = User(
            username="creator_oversized_request",
            role="creator",
            password=generate_password_hash("StrongPass123"),
        )
        db.session.add(user)
        db.session.commit()

    client = app.test_client()
    client.post(
        "/login",
        data={
            "username": "creator_oversized_request",
            "password": "StrongPass123",
            "role": "creator",
        },
    )

    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 1024)
    store = Mock(return_value="/should-not-be-written.jpg")
    import app as app_module
    monkeypatch.setattr(app_module, "_store_image", store)

    response = client.post(
        "/upload",
        data={
            "photo": (io.BytesIO(b"x" * 4096), "oversized.jpg"),
            "title": "Oversized request",
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 413
    assert response.get_data(as_text=True) == "Upload too large"
    store.assert_not_called()

def test_avatar_upload_request_byte_limit_returns_413_before_storage(monkeypatch):
    from unittest.mock import Mock
    import app as app_module

    with app.app_context():
        user = User(
            username="creator_oversized_avatar",
            role="creator",
            password=generate_password_hash("StrongPass123"),
        )
        db.session.add(user)
        db.session.commit()

    client = app.test_client()
    client.post(
        "/login",
        data={
            "username": "creator_oversized_avatar",
            "password": "StrongPass123",
            "role": "creator",
        },
    )

    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 1024)
    store = Mock(return_value="/should-not-be-written.jpg")
    monkeypatch.setattr(app_module, "_store_image", store)

    response = client.post(
        "/edit_profile",
        data={
            "avatar": (io.BytesIO(b"x" * 4096), "oversized-avatar.jpg"),
            "bio": "Test profile",
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 413
    assert response.get_data(as_text=True) == "Upload too large"
    store.assert_not_called()
