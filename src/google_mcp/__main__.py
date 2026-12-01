"""命令行入口：默认启动 stdio MCP 服务；`auth` 做授权；`check` 做只读自检。"""

from __future__ import annotations

import argparse
import sys

from . import admob, ads, analytics, auth


def _check() -> int:
    try:
        granted = auth.granted_scopes()
    except auth.AuthError as error:
        print(error)
        return 1
    missing = [s for s in auth.SCOPES if s not in granted]
    print("缺少的授权范围：", [s.rsplit("/", 1)[-1] for s in missing] or "无")
    failed = 0
    # Play 接口没有“列出应用”，授权范围齐了就算通过。
    probes = (
        ("Google Ads", lambda: f"{len(ads.list_accounts())} 个账号"),
        ("Analytics", lambda: f"{len(analytics.list_properties())} 个媒体资源"),
        ("AdMob", lambda: f"{len(admob.inventory()['ad_units'])} 个广告位"),
    )
    for name, probe in probes:
        try:
            print(f"{name}: 正常，{probe()}")
        except Exception as error:  # noqa: BLE001  自检要把三项都跑完
            failed += 1
            print(f"{name}: 失败，{str(error).splitlines()[0]}")
    return 1 if failed or missing else 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="google-mcp")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="启动 MCP 服务（默认）")
    commands.add_parser("check", help="只读自检授权和接口")
    auth_parser = commands.add_parser("auth", help="OAuth 授权")
    steps = auth_parser.add_subparsers(dest="step", required=True)
    start = steps.add_parser("start", help="打印授权链接")
    start.add_argument("--login-hint", help="预填的 Google 账号")
    finish = steps.add_parser("finish", help="用跳转后的网址完成授权")
    finish.add_argument("file", nargs="?", help="存有跳转网址的文件；省略则从标准输入读")
    args = parser.parse_args()

    try:
        if args.command == "check":
            sys.exit(_check())
        if args.command == "auth" and args.step == "start":
            print(auth.start(args.login_hint))
        elif args.command == "auth":
            if args.file:
                with open(args.file, encoding="utf-8") as handle:
                    url = handle.read()
            else:
                url = sys.stdin.readline()
            granted = auth.finish(url)
            print("授权完成：", [s.rsplit("/", 1)[-1] for s in granted])
        else:
            from .server import server

            server.run("stdio")
    except auth.AuthError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
