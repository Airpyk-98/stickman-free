"""
Stickman Free — Live NVIDIA NIM Model Catalog Loader (GitHub Actions Worker)
Reads the user's NVIDIA NIM API key from Firestore users/{uid}/settings/config,
queries https://integrate.api.nvidia.com/v1/models, and persists the sorted catalog
back to Firestore users/{uid}/settings/models_cache so it syncs across all devices.
"""
import json
import os
import sys
from datetime import datetime, timezone
import requests
import firebase_admin
from firebase_admin import credentials, firestore

NIM_MODELS_URL = "https://integrate.api.nvidia.com/v1/models"


def init_firestore():
    sa_raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa_raw:
        raise RuntimeError("Missing FIREBASE_SERVICE_ACCOUNT environment variable.")
    cred = credentials.Certificate(json.loads(sa_raw))
    firebase_admin.initialize_app(cred)
    return firestore.client()


def iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    uid = os.environ.get("TARGET_UID", "").strip()
    if not uid:
        sys.exit("Missing TARGET_UID environment variable.")

    db = init_firestore()
    config_ref = db.collection("users").document(uid).collection("settings").document("config")
    cache_ref = db.collection("users").document(uid).collection("settings").document("models_cache")

    cache_ref.set({
        "status": "loading",
        "error": None,
        "updated_at": iso_now(),
    }, merge=True)

    try:
        cfg_snap = config_ref.get()
        cfg = cfg_snap.to_dict() if cfg_snap.exists else {}
        api_key = (cfg.get("nvidia_api_key") or "").strip()
        if not api_key:
            raise ValueError("No NVIDIA NIM API key saved in Settings yet.")

        resp = requests.get(
            NIM_MODELS_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            },
            timeout=60,
        )
        if resp.status_code == 401 or resp.status_code == 403:
            raise ValueError(f"NVIDIA NIM rejected the API key (HTTP {resp.status_code}). Check your nvapi-... key.")
        resp.raise_for_status()

        payload = resp.json()
        raw_models = payload.get("data", [])
        if not isinstance(raw_models, list):
            raise ValueError("Unexpected response format from NVIDIA NIM /v1/models.")

        # Priority ranking for scripting & storyboard coding models while keeping ALL models available
        priority_terms = [
            "deepseek-ai/deepseek-v3",
            "deepseek-ai/deepseek-r1",
            "qwen/qwen3",
            "qwen/qwen2.5-72b",
            "meta/llama-3.3-70b",
            "meta/llama-3.1-405b",
            "nvidia/llama-3.3-nemotron",
            "nvidia/llama-3.1-nemotron",
            "moonshotai/kimi",
            "mistralai/mistral-large",
        ]

        def rank_key(item):
            mid = str(item.get("id", "")).lower()
            for idx, term in enumerate(priority_terms):
                if term in mid:
                    return (0, idx, mid)
            if any(x in mid for x in ["embed", "rerank", "guard", "parse", "ocr", "clip", "reward"]):
                return (2, 0, mid)
            return (1, 0, mid)

        models = []
        seen = set()
        for m in sorted(raw_models, key=rank_key):
            mid = str(m.get("id", "")).strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            owner = str(m.get("owned_by", mid.split("/")[0] if "/" in mid else "nvidia"))
            recommended = any(t in mid.lower() for t in priority_terms)
            models.append({
                "id": mid,
                "owned_by": owner,
                "recommended": recommended,
            })

        cache_ref.set({
            "status": "ready",
            "count": len(models),
            "models": models,
            "error": None,
            "updated_at": iso_now(),
        })
        print(f"[fetch_models] Loaded {len(models)} NVIDIA NIM models for uid={uid}")

    except Exception as exc:
        err_msg = str(exc)
        print(f"[fetch_models] ERROR: {err_msg}", file=sys.stderr)
        cache_ref.set({
            "status": "error",
            "error": err_msg,
            "updated_at": iso_now(),
        }, merge=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
