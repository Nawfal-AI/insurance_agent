"""Generate an API key and the server-side entry for AUTH_KEYS_JSON (only the SHA-256 digest is stored).

    python scripts/create_api_key.py alice caseworker
    python scripts/create_api_key.py bob supervisor
"""
import json
import secrets
import sys

from insurance_agent.security.auth import ROLE_PERMISSIONS, hash_key

if len(sys.argv) != 3 or sys.argv[2] not in ROLE_PERMISSIONS:
    sys.exit(f"usage: create_api_key.py <user> <{'|'.join(ROLE_PERMISSIONS)}>")
key = "ia_" + secrets.token_urlsafe(32)
print("API KEY (give to the user, shown once):", key)
print("Add to AUTH_KEYS_JSON / Secrets Manager:")
print(json.dumps({hash_key(key): {"user": sys.argv[1], "role": sys.argv[2]}}, indent=2))
