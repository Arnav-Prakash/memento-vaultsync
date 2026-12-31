from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx


class SyncthingError(RuntimeError):
    """Raised when a Syncthing REST API request fails."""


class SyncthingClient:
    """REST client for the local Syncthing instance."""

    def __init__(self, gui_url: str, api_key: str, timeout: float = 5.0) -> None:
        self.gui_url = gui_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.verify = not self.gui_url.startswith(
            ("https://127.0.0.1", "https://localhost", "https://[::1]")
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
    ) -> Any:
        url = f"{self.gui_url}{path}"
        try:
            resp = httpx.request(
                method,
                url,
                headers={"X-API-Key": self.api_key},
                json=json_body,
                timeout=self.timeout,
                verify=self.verify,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise SyncthingError(str(exc)) from exc

        if not resp.content:
            return None

        try:
            return resp.json()
        except ValueError as exc:
            raise SyncthingError(f"Invalid JSON from {path}: {exc}") from exc

    def status(self) -> dict[str, Any]:
        data = self._request("GET", "/rest/system/status")
        if not isinstance(data, dict):
            raise SyncthingError("Unexpected response format for system status.")
        return data

    def devices(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/rest/config/devices")
        if not isinstance(data, list):
            raise SyncthingError("Unexpected response format for devices list.")
        return data

    def folders(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/rest/config/folders")
        if not isinstance(data, list):
            raise SyncthingError("Unexpected response format for folders list.")
        return data

    def find_folder_by_id(self, folder_id: str) -> dict[str, Any] | None:
        for folder in self.folders():
            if folder.get("id") == folder_id:
                return folder
        return None

    def find_folder_by_path(self, path: str | Path) -> dict[str, Any] | None:
        target = Path(path).expanduser().resolve()
        for folder in self.folders():
            raw_path = folder.get("path")
            if raw_path and Path(str(raw_path)).expanduser().resolve() == target:
                return folder
        return None

    def add_folder(
        self,
        folder_id: str,
        label: str,
        path: str | Path,
        device_ids: list[str] | None = None,
        *,
        folder_type: str = "sendreceive",
        rescan_interval_s: int = 3600,
    ) -> dict[str, Any]:
        """Register a new folder in Syncthing and share it with selected peers."""
        if self.find_folder_by_id(folder_id) is not None:
            raise SyncthingError(f"Syncthing folder ID '{folder_id}' already exists.")

        my_id = str(self.status().get("myID", "")).strip()
        ordered_ids: list[str] = []
        for candidate in ([my_id] if my_id else []) + list(device_ids or []):
            clean = candidate.strip()
            if clean and clean not in ordered_ids:
                ordered_ids.append(clean)

        payload: dict[str, Any] = {
            "id": folder_id,
            "label": label,
            "path": str(Path(path).expanduser().resolve()),
            "type": folder_type,
            "rescanIntervalS": rescan_interval_s,
            "fsWatcherEnabled": True,
            "fsWatcherDelayS": 10,
            "devices": [{"deviceID": dev_id} for dev_id in ordered_ids],
        }

        encoded_id = quote(folder_id, safe="")
        self._request("PUT", f"/rest/config/folders/{encoded_id}", json_body=payload)
        return payload
