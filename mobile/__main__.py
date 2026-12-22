"""Chess Vision AI Mobile — запуск мобильной версии (PWA).

Откройте показанный адрес на телефоне, и приложение заработает в браузере как
обычная мобильная программа. Stockfish и распознавание доски выполняются на
компьютере или сервере, где запущен этот процесс.

Запуск из корня проекта:
    python -m mobile
    python -m mobile --port 8080 --no-browser
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

# Поддержка прямого запуска: python mobile/__main__.py
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def local_ipv4_addresses() -> list[str]:
    """Возвращает вероятные LAN-адреса компьютера (без loopback)."""
    ips: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    # Адрес интерфейса, через который система выходит в сеть.
    for probe in ("8.8.8.8", "10.255.255.255", "192.168.0.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.3)
                s.connect((probe, 80))
                ips.add(s.getsockname()[0])
        except OSError:
            pass
        if ips - {"127.0.0.1"}:
            break

    def _is_lan(ip: str) -> bool:
        if ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
            return False
        return True

    def _rank(ip: str) -> tuple[int, str]:
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        if ip.startswith("172."):
            return (2, ip)
        return (3, ip)

    return sorted((ip for ip in ips if _is_lan(ip)), key=_rank)


def _print_banner(host: str, port: int) -> None:
    print()
    print("=" * 62)
    print("  ♞  Chess Vision AI — мобильная версия")
    print("=" * 62)
    print(f"  На этом компьютере:  http://localhost:{port}/")
    if host in ("0.0.0.0", "::"):
        ips = local_ipv4_addresses()
        if ips:
            print("  На телефоне (тот же Wi-Fi):")
            for ip in ips:
                print(f"      http://{ip}:{port}/")
        else:
            print("  Не удалось определить LAN-адрес. Узнайте IP компьютера в настройках сети.")
    else:
        print(f"  Сервер слушает только {host}:{port}")
    print("-" * 62)
    print("  Windows может спросить про доступ к сети — разрешите для частных сетей.")
    print("  Для установки как приложение (PWA) с телефона нужен HTTPS-адрес")
    print("  (облако/Docker) либо добавьте ярлык на главный экран в браузере.")
    print("  Остановить сервер: Ctrl+C")
    print("=" * 62)
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chess Vision AI — мобильная версия (PWA)")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"), help="Адрес прослушивания (по умолчанию 0.0.0.0 — доступен с телефона в той же сети)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")), help="Порт (по умолчанию 8000)")
    parser.add_argument("--engine", default=None, help="Путь к Stockfish (необязательно)")
    parser.add_argument("--no-browser", action="store_true", help="Не открывать браузер на компьютере")
    args = parser.parse_args(argv)

    # Импорт после разбора аргументов, чтобы --help отвечал мгновенно.
    from mobile.server import create_app
    from mobile.service import MobileEngineService

    service = MobileEngineService(args.engine)
    app = create_app(service=service, warmup=True)

    _print_banner(args.host, args.port)

    if not args.no_browser:
        def _open_browser() -> None:
            time.sleep(0.9)
            try:
                webbrowser.open(f"http://localhost:{args.port}/")
            except Exception:
                pass

        threading.Thread(target=_open_browser, name="open-browser", daemon=True).start()

    try:
        app.run(host=args.host, port=args.port, debug=False, threaded=True, use_reloader=False)
    except OSError as exc:
        print(f"\nНе удалось запустить сервер на {args.host}:{args.port}: {exc}", file=sys.stderr)
        print("Возможно, порт уже занят. Попробуйте: python -m mobile --port 8080", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
