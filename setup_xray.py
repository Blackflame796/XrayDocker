#!/usr/bin/env python3
"""XrayManager: VLESS + WebSocket + TLS behind EdgeProxy.

The server listens on an internal Docker port and is published only through
the existing EdgeProxy nginx on 443. No Xray ports are exposed to the host.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
EXAMPLE_FILE = os.path.join(BASE_DIR, "settings.example.json")
CONF_DIR = os.path.join(BASE_DIR, "xray_config")
DATA_FILE = os.path.join(CONF_DIR, "data.json")

DEFAULTS = {
    "public_host": "vpn.example.com",
    "ws_path": "/replace-with-random-hex",
    "ws_port": 8443,
    "image": "teddysun/xray:26.3.27",
}


def load_settings():
    """Load settings.json, falling back to the example file for a dry run."""
    using_example = False
    path = SETTINGS_FILE
    if not os.path.exists(path):
        path = EXAMPLE_FILE
        using_example = True
    if not os.path.exists(path):
        print("❌ settings.json not found.")
        print("   Copy settings.example.json to settings.json and fill in real values.")
        sys.exit(1)

    with open(path, "r") as f:
        settings = json.load(f)
    for key, value in DEFAULTS.items():
        settings.setdefault(key, value)

    host = str(settings["public_host"]).strip().rstrip(".")
    if not host or "/" in host or "://" in host:
        print("❌ public_host must be a bare hostname, for example vpn.example.com")
        sys.exit(1)
    settings["public_host"] = host

    ws_path = str(settings["ws_path"]).strip()
    if not ws_path.startswith("/"):
        ws_path = "/" + ws_path
    if any(ch.isspace() for ch in ws_path):
        print("❌ ws_path must not contain whitespace.")
        sys.exit(1)
    if ws_path == "/" or len(ws_path) < 8:
        print("❌ ws_path must be a random path of at least 8 characters, not '/'.")
        sys.exit(1)
    if any(ch in ws_path for ch in "?#"):
        print("❌ ws_path must not contain '?' or '#'.")
        sys.exit(1)
    settings["ws_path"] = ws_path

    lowered = ws_path.lower()
    for word in ("xray", "vpn", "proxy", "vless", "reality"):
        if word in lowered:
            print(f"⚠️ ws_path contains '{word}'. Use a random hex path instead.")
            break

    try:
        port = int(settings["ws_port"])
    except (TypeError, ValueError):
        print("❌ ws_port must be an integer.")
        sys.exit(1)
    if not 1 <= port <= 65535:
        print("❌ ws_port must be between 1 and 65535.")
        sys.exit(1)
    settings["ws_port"] = port

    settings["image"] = str(settings["image"]).strip()
    if not settings["image"]:
        print("❌ image must not be empty.")
        sys.exit(1)

    if using_example:
        print("⚠️ settings.json not found; using settings.example.json.")
        print("   Destructive menu options are disabled until settings.json exists.")

    return settings, using_example


SETTINGS, USING_EXAMPLE = load_settings()
PUBLIC_HOST = SETTINGS["public_host"]
WS_PATH = SETTINGS["ws_path"]
WS_PORT = SETTINGS["ws_port"]
IMAGE = SETTINGS["image"]


def get_docker_output(cmd_list):
    try:
        base_cmd = ["docker", "run", "--rm", "--platform", "linux/amd64", IMAGE]
        result = subprocess.run(
            base_cmd + cmd_list, capture_output=True, text=True, timeout=60
        )
        if result.returncode != 0:
            print(f"❌ Docker error: {result.stderr.strip()}")
            return ""
        return result.stdout.strip()
    except Exception as exc:
        print(f"❌ Docker error: {exc}")
        return ""


def gen_uuid():
    output = get_docker_output(["xray", "uuid"])
    return output.splitlines()[0].strip() if output else ""


def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r") as f:
            data = json.load(f)
        data.setdefault("users", {})
        return data
    return {"users": {}}


def save_data(data):
    os.makedirs(CONF_DIR, exist_ok=True)
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2)


def backup_state():
    if not os.path.isdir(CONF_DIR):
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for name in ("config.json", "data.json"):
        src = os.path.join(CONF_DIR, name)
        if os.path.exists(src):
            dst = f"{src}.bak-{stamp}"
            shutil.copy2(src, dst)
            print(f"💾 Backup: {dst}")


def update_xray_config(data):
    """Write a clean WS-only config. No REALITY, no published ports."""
    clients = [{"id": uid, "email": name} for name, uid in data["users"].items()]
    sockopt = {
        "tcpFastOpen": True,
        "tcpKeepAliveIdle": 60,
        "tcpKeepAliveInterval": 30,
        "tcpUserTimeout": 10000,
    }
    config = {
        "log": {"loglevel": "warning"},
        "dns": {
            "servers": [
                {"address": "8.8.8.8", "queryStrategy": "UseIPv4"},
                {"address": "1.1.1.1", "queryStrategy": "UseIPv4"},
            ],
            "queryStrategy": "UseIPv4",
        },
        "inbounds": [
            {
                "port": WS_PORT,
                "listen": "0.0.0.0",
                "protocol": "vless",
                "tag": "vless-ws",
                "settings": {"clients": clients, "decryption": "none"},
                "streamSettings": {
                    "network": "ws",
                    "security": "none",
                    "wsSettings": {"path": WS_PATH},
                    "sockopt": sockopt,
                },
                "sniffing": {
                    "enabled": True,
                    "destOverride": ["http", "tls", "quic"],
                },
            }
        ],
        "outbounds": [
            {
                "protocol": "freedom",
                "tag": "direct",
                "settings": {
                    "sockopt": {"domainStrategy": "UseIPv4", **sockopt}
                },
            },
            {"protocol": "blackhole", "tag": "block"},
        ],
    }
    os.makedirs(CONF_DIR, exist_ok=True)
    with open(os.path.join(CONF_DIR, "config.json"), "w") as f:
        json.dump(config, f, indent=2)


def validate_config():
    print("🧪 Проверка конфигурации Xray...")
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{CONF_DIR}:/etc/xray",
            IMAGE,
            "xray",
            "-test",
            "-config",
            "/etc/xray/config.json",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print("❌ Конфигурация не прошла проверку:")
        print((result.stdout + result.stderr).strip())
        return False
    print("✅ Конфигурация корректна.")
    return True


def restart_container():
    print("🔄 Перезапуск контейнера...")
    old_id = subprocess.run(
        ["docker", "ps", "-aqf", "name=xray-server"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if old_id:
        subprocess.run(["docker", "stop", "xray-server"], capture_output=True)
        subprocess.run(["docker", "rm", "xray-server"], capture_output=True)

    network = subprocess.run(
        ["docker", "network", "inspect", "proxy_net"], capture_output=True
    )
    if network.returncode != 0:
        print("❌ Сеть proxy_net не найдена — nginx не сможет достучаться до Xray.")
        print("   Создайте её или подключите EdgeProxy к этой сети.")
        return

    run_cmd = [
        "docker",
        "run",
        "-d",
        "--name",
        "xray-server",
        "--restart",
        "always",
        "--network",
        "proxy_net",
        "-v",
        f"{CONF_DIR}:/etc/xray",
        IMAGE,
    ]
    new_id = subprocess.run(run_cmd, capture_output=True, text=True).stdout.strip()
    if not new_id:
        print("❌ Не удалось запустить xray-server.")
        return
    print(f"🚀 Контейнер запущен: {new_id[:12]}")
    print("   Порты не публикуются; EdgeProxy ходит в него по proxy_net.")


def show_links(data):
    if not data["users"]:
        print("⚠️ Список пользователей пуст.")
        return
    path = urllib.parse.quote(WS_PATH, safe="")
    print("\n" + "=" * 60)
    print("🔗 КЛЮЧИ (VLESS + WS/TLS, публичный порт 443):")
    for name, uid in data["users"].items():
        label = urllib.parse.quote(name)
        link = (
            f"vless://{uid}@{PUBLIC_HOST}:443?encryption=none&security=tls"
            f"&sni={PUBLIC_HOST}&fp=chrome&type=ws&host={PUBLIC_HOST}"
            f"&path={path}#{label}"
        )
        print(f"\n👉 {name}:\n{link}")
    print("=" * 60)


def main():
    while True:
        data = load_data()
        print("\n--- МЕНЕДЖЕР XRAY (WS/TLS) ---")
        print("1. Показать список всех ключей (ссылок)")
        print("2. Добавить нового пользователя")
        print("3. Удалить пользователя")
        print("4. Перезапустить контейнер (применить настройки)")
        print("5. Создать с нуля (новые ключи, удаление старого)")
        print("6. Удалить текущий контейнер")
        print("0. Выход")

        choice = input("\nВыберите действие: ").strip()

        if choice == "1":
            show_links(data)

        elif choice in {"2", "3", "4", "5", "6"} and USING_EXAMPLE:
            print("❌ Сначала создайте settings.json с реальными значениями.")

        elif choice == "2":
            name = input("Введите имя нового пользователя: ").strip()
            if not name:
                print("❌ Пустое имя.")
                continue
            if name in data["users"]:
                print("❌ Пользователь уже существует.")
                continue
            uid = gen_uuid()
            if not uid:
                print("❌ Не удалось сгенерировать UUID.")
                continue
            data["users"][name] = uid
            save_data(data)
            print(f"✅ Пользователь {name} добавлен. Запустите пункт 4.")

        elif choice == "3":
            name = input("Введите имя для удаления: ").strip()
            if name not in data["users"]:
                print("❌ Пользователь не найден.")
            else:
                del data["users"][name]
                save_data(data)
                print(f"✅ Пользователь {name} удалён. Запустите пункт 4.")

        elif choice == "4":
            if not data["users"]:
                print("⚠️ Сначала добавьте хотя бы одного пользователя.")
                continue
            backup_state()
            update_xray_config(data)
            if validate_config():
                restart_container()

        elif choice == "5":
            print("⚠️ Это удалит пользователей и создаст новые UUID.")
            if input("Продолжить? (y/N): ").strip().lower() != "y":
                continue
            raw = input("Имена через запятую [Admin]: ").strip()
            names = [name.strip() for name in raw.split(",") if name.strip()]
            names = list(dict.fromkeys(names)) or ["Admin"]

            new_users = {}
            for name in names:
                uid = gen_uuid()
                if not uid:
                    print("❌ Не удалось сгенерировать UUID; данные не изменены.")
                    break
                new_users[name] = uid
            else:
                backup_state()
                data = {"users": new_users}
                save_data(data)
                update_xray_config(data)
                if validate_config():
                    restart_container()
                    show_links(data)

        elif choice == "6":
            old_id = subprocess.run(
                ["docker", "ps", "-aqf", "name=xray-server"],
                capture_output=True,
                text=True,
            ).stdout.strip()
            if old_id:
                subprocess.run(["docker", "stop", "xray-server"], capture_output=True)
                subprocess.run(["docker", "rm", "xray-server"], capture_output=True)
                print(f"🛑 Контейнер {old_id[:12]} удалён.")
            else:
                print("ℹ️ Контейнер не запущен.")

        elif choice == "0":
            sys.exit(0)

        else:
            print("❌ Неверный ввод.")


if __name__ == "__main__":
    main()
