"""Locate the user-provided official client without starting it."""

import json
import os
import sys
from pathlib import Path
from arkrogue.core.client_version import (
    VERSION,
    BINARY_PATH,
    METADATA_PATH,
    HOT_MANIFEST_PATH,
)


def registered_game_directories():
    if sys.platform != "win32":
        return
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            access = winreg.KEY_READ | view
            try:
                with winreg.OpenKey(hive, uninstall, access=access) as entries:
                    for index in range(winreg.QueryInfoKey(entries)[0]):
                        try:
                            name = winreg.EnumKey(entries, index)
                            with winreg.OpenKey(entries, name, access=access) as entry:
                                if (
                                    winreg.QueryValueEx(entry, "DisplayName")[0]
                                    != "鹰角启动器"
                                ):
                                    continue
                                location = winreg.QueryValueEx(
                                    entry, "InstallLocation"
                                )[0]
                        except OSError:
                            continue
                        if isinstance(location, str) and location.strip():
                            games = Path(os.path.expandvars(location.strip())) / "games"
                            yield games / "Arknights Game"
                            yield games / "Arknights"
            except OSError:
                continue


def discover_client(state, *, explicit_client=None):
    def valid(client):
        return all(
            (client / name).is_file()
            for name in ("Arknights.exe", BINARY_PATH, METADATA_PATH)
        )

    if explicit_client is not None:
        client = Path(explicit_client).resolve()
        if not valid(client):
            raise FileNotFoundError(f"指定目录缺少官方客户端文件：{client}")
        return client

    def candidates():
        configured = os.environ.get("ARKROGUE_PC_CLIENT")
        if configured:
            yield Path(configured).expanduser().resolve()
        sources = state / "sources.json"
        if sources.is_file():
            saved = json.loads(sources.read_bytes())
            registry = state / "game-versions.json"
            active = (
                json.loads(registry.read_bytes())["active"]
                if registry.is_file()
                else None
            )
            for key in dict.fromkeys((active, VERSION, *saved)):
                if saved.get(key):
                    yield Path(saved[key])
        yield from registered_game_directories()

    fallback = None
    for client in candidates():
        if client.is_absolute() and valid(client):
            if (client / HOT_MANIFEST_PATH).is_file():
                return client
            if fallback is None:
                fallback = client
    return fallback
