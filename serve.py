"""ASGI entrypoint:  uvicorn serve:app --host 0.0.0.0 --port 8080
Loads a local .env if present (development convenience; in AWS the environment comes from ECS/Secrets Manager).
The service (index, LLM client, DB) is built in the app's startup lifespan, not at import time."""
try:
    from dotenv import load_dotenv
    load_dotenv()                      # never overrides variables already set in the real environment
except ImportError:
    pass

from insurance_agent.api.app import create_app  # noqa: E402

app = create_app()


if __name__ == "__main__":      # lets `python serve.py` start the server (same as: uvicorn serve:app --port 8080)
    import os

    import uvicorn
    uvicorn.run("serve:app", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8080")))
