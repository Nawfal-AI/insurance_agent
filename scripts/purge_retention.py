"""Delete question/answer text older than storage.retention_days (metrics and audit rows are kept).
Run daily, e.g. as an ECS scheduled task:  python scripts/purge_retention.py"""
from insurance_agent.config import load_config
from insurance_agent.store import Store

cfg = load_config()
n = Store(cfg.resolve_path("storage.database_path")).purge_text_older_than(cfg.get("storage.retention_days", 30))
print(f"purged text of {n} run(s)")
