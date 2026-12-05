import os
from waitress import serve
from app import create_app
from app.config import MAX_CONTENT_LENGTH
app = create_app()
if __name__ == "__main__":
    serve(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
        threads=int(os.environ.get("THREADS", "16")),
        max_request_body_size=MAX_CONTENT_LENGTH + (64 * 1024 * 1024),
        channel_timeout=int(os.environ.get("CHANNEL_TIMEOUT", "3600")),
    )