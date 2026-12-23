"""Backend for the desktop chip and the plugin settings page.

The agent half writes ``status.json`` and ``catalog.json`` in the plugin-data root. This route only
reads them, plus one explicit public-catalog refresh: no credentials, no config writes.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()


def _plugin_data(name: str = "model-peak-switch") -> Path:
    from plugins.plugin_storage import plugin_data_dir
    return plugin_data_dir(name)


def _snapshot_path() -> Path:
    """Per-plugin data root; fall back to the old in-tree path for pre-3.0.3 snapshots."""
    try:
        return _plugin_data() / "status.json"
    except Exception:
        return Path(__file__).resolve().parent.parent / "status.json"


def _catalog_path() -> Path:
    try:
        return _plugin_data() / "catalog.json"
    except Exception:
        return Path(__file__).resolve().parent.parent / "catalog.json"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _model_rows(catalog: dict) -> list[dict]:
    models = catalog.get("models") if isinstance(catalog.get("models"), dict) else {}
    rows = []
    for model_id in sorted(models):
        entry = models.get(model_id)
        if not isinstance(entry, dict):
            continue
        rows.append({
            "id": model_id,
            "efforts": entry.get("efforts") if isinstance(entry.get("efforts"), list) else [],
            "output": entry.get("output"),
        })
    return rows


def _models_payload() -> dict:
    catalog = _read_json(_catalog_path())
    rows = _model_rows(catalog)
    return {
        "ready": bool(rows),
        "url": catalog.get("url") or "",
        "fetched_at": catalog.get("fetched_at") or 0,
        "models": rows,
    }


@router.get("/status")
async def status() -> dict:
    payload = _read_json(_snapshot_path())
    return payload if payload else {"reason": "unknown", "shown": "", "active": "", "phase": "idle"}


@router.get("/models")
async def models() -> dict:
    return _models_payload()


@router.post("/refresh")
async def refresh() -> dict:
    """Fetch the provider's public catalog once, cache it for the settings page and the agent."""
    snapshot = _read_json(_snapshot_path())
    url = str(snapshot.get("catalog_url") or "").strip()
    if not url:
        return {"ok": False, "error": "No catalog URL yet — send one message first."}
    version = str(snapshot.get("version") or "3.1.0")
    import httpx

    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=20.0) as client:
            response = await client.get(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": f"model-peak-switch/{version} (+hermes-plugin)",
                },
            )
        if 300 <= response.status_code < 400:
            return {"ok": False, "error": f"unexpected redirect {response.status_code} for {url}"}
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    rows = payload.get("data") if isinstance(payload, dict) else None
    models: dict[str, dict] = {}
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        capabilities = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
        reasoning = capabilities.get("reasoning") if isinstance(capabilities.get("reasoning"), dict) else {}
        efforts = reasoning.get("effort")
        cost = row.get("cost") if isinstance(row.get("cost"), dict) else {}
        multipliers = cost.get("multipliers")
        limit = row.get("limit") if isinstance(row.get("limit"), dict) else {}
        output = limit.get("output")
        models[str(row["id"])] = {
            "efforts": [str(e) for e in efforts] if isinstance(efforts, list) else [],
            "multipliers": multipliers if isinstance(multipliers, list) else [],
            "output": int(output) if isinstance(output, (int, float)) and output > 0 else None,
        }
    if not models:
        return {"ok": False, "error": "The catalog response has no models."}

    try:
        target = _catalog_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.tmp{os.getpid()}")
        tmp.write_text(json.dumps({"fetched_at": time.time(), "url": url, "models": models},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:
        return {"ok": False, "error": f"cache write failed: {exc}"}
    return {"ok": True, **_models_payload()}


@router.post("/toggle")
async def toggle(body: dict) -> dict:
    """Switch automatic switching on/off from the chip (same effect as /peak on|off).

    Writes the plugin's durable ``auto`` flag (state, namespaced exactly like the agent half).
    """
    enabled = body.get("auto_switch")
    if not isinstance(enabled, bool):
        return {"ok": False, "error": "auto_switch must be a boolean"}
    try:
        from plugins.plugin_storage import plugin_data_dir
        from hermes_cli.plugins_state import PluginState

        plugin_data_dir("model-peak-switch")  # forces the profile-scoped data root to exist
        PluginState("model-peak-switch", "agent-plugin-model-peak-switch-32628959").set(
            "auto", enabled)
    except Exception as exc:
        return {"ok": False, "error": f"state write failed: {exc}"}
    return {"ok": True, "auto_switch": enabled}
