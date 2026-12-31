from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from memento_vaultsync.syncthing import SyncthingClient, SyncthingError


class _FakeResponse:
    def __init__(self, payload: Any) -> None:
        self._payload = payload
        self.content = b"" if payload is None else b"{}"

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self._payload


def test_add_folder_includes_self_and_deduplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def _fake_request(
        method: str,
        url: str,
        **_kwargs: Any,
    ) -> _FakeResponse:
        if method == "GET" and url.endswith("/rest/config/folders"):
            return _FakeResponse([])
        if method == "GET" and url.endswith("/rest/system/status"):
            return _FakeResponse({"myID": "SELF-ID-123"})
        if method == "PUT":
            captured["url"] = url
            captured["json"] = _kwargs.get("json")
            return _FakeResponse(None)
        raise AssertionError(f"Unexpected call: {method} {url}")

    monkeypatch.setattr(httpx, "request", _fake_request)

    client = SyncthingClient("http://127.0.0.1:8384", "secret")
    folder_path = tmp_path / "StudyVault"
    result = client.add_folder(
        "study-vault",
        "Study Vault",
        folder_path,
        ["PEER-A", "SELF-ID-123", "PEER-B", "PEER-A"],
    )

    assert captured["url"].endswith("/rest/config/folders/study-vault")
    assert [d["deviceID"] for d in result["devices"]] == [
        "SELF-ID-123",
        "PEER-A",
        "PEER-B",
    ]
    assert result["path"] == str(folder_path.resolve())


def test_add_folder_rejects_duplicate_id(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_request(*_args: Any, **_kwargs: Any) -> _FakeResponse:
        return _FakeResponse([{"id": "existing-id", "path": "/tmp/a"}])

    monkeypatch.setattr(httpx, "request", _fake_request)

    client = SyncthingClient("http://127.0.0.1:8384", "secret")
    with pytest.raises(SyncthingError, match="already exists"):
        client.add_folder("existing-id", "Dup", "/tmp/b")
