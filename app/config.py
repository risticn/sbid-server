import os

# Admin API key comes from the environment (.env, passed in by docker-compose).
# The server refuses to start if it is missing or too short.
ADMIN_API_KEY = os.environ.get("SBID_ADMIN_API_KEY", "").strip()

if len(ADMIN_API_KEY) < 32:
    raise RuntimeError(
        "SBID_ADMIN_API_KEY is missing or shorter than 32 characters. "
        "Set it in .env and pass it to the sbid-api container."
    )
