import os
import secrets
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, g

from routes.shop import shop, initialize_database


def create_app(test_config=None):
    """앱 설정, 데이터베이스, 화면 경로를 한곳에서 준비합니다."""
    load_dotenv()

    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE=os.environ.get("DATABASE")
        or str(Path(app.instance_path) / "vibe-fashion.sqlite"),
        SUPABASE_URL=os.environ.get("SUPABASE_URL", ""),
        SUPABASE_PUBLISHABLE_KEY=os.environ.get("SUPABASE_PUBLISHABLE_KEY", ""),
    )

    if test_config:
        app.config.update(test_config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)

    @app.teardown_appcontext
    def close_database(_error=None):
        """요청이 끝나면 현재 요청에서 연 데이터베이스를 닫습니다."""
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    with app.app_context():
        initialize_database()

    app.register_blueprint(shop)
    return app


# Gunicorn은 app:app 이름으로 실행합니다.
app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
