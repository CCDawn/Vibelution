"""Operator CLI for Kaggle discovery, Santa evaluation and one-shot submissions."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from vibelution_storage import resolve_project_runtime_home

from . import competition, reader, receipts, santa_study, squares
from .api_channel import ApiChannel
from .channels import Dispatch, identity


def discover(slug, profile):
    url = "https://www.kaggle.com/competitions/" + slug
    with ThreadPoolExecutor(2) as pool:
        entries, pages = pool.map(
            lambda op: reader.read_cli(profile, op, slug), ("list", "pages")
        )
    matching = [e for e in entries or [] if isinstance(e, dict) and e.get("ref") == url]
    if len(matching) != 1:
        raise ValueError("未找到唯一匹配的官方赛题")
    item = matching[0]
    sections = {
        p["name"].lower(): p["content"]
        for p in pages or []
        if isinstance(p, dict)
        and isinstance(p.get("name"), str)
        and isinstance(p.get("content"), str)
    }
    rules = sections.get("rules", "")
    medals = None
    if re.search(r"will award points (?:&|and) medals", rules, re.IGNORECASE):
        medals = True
    elif re.search(
        r"does not (?:award|count towards Kaggle ranking) points or medals",
        rules,
        re.IGNORECASE,
    ):
        medals = False
    details = {
        k: item.get(k)
        for k in ("category", "reward", "deadline", "teamCount", "userHasEntered")
    }
    return {
        **details,
        "url": url,
        "medals": medals,
        "rulesUrl": url + "/rules",
        "timeline": sections.get("timeline", "")[:2500],
        "prizes": sections.get("prizes", "")[:2200],
        "codeCompetition": "code requirements" in sections,
        "localEvaluator": slug in (competition.SANTA, squares.SLUG),
    }


def _parser():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("url", help="Kaggle 官方比赛链接")
    parser.add_argument(
        "--profile",
        choices=["local", "laptop"],
        default=os.getenv("VIBELUTION_KAGGLE_READER", "local"),
    )
    for browser in ("embedded", "desktop"):
        parser.add_argument(
            "--" + browser, nargs=2, metavar=("LOOPBACK_HTTP", "PAGE_ID")
        )
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("inspect")
    commands.add_parser("rules")
    commands.add_parser("probe").add_argument("--account", required=True)
    commands.add_parser("board").add_argument("--team", default="")
    offline = commands.add_parser("evaluate")
    offline.add_argument("--puzzles", required=True, type=Path)
    offline.add_argument("--practice", action="store_true")
    offline.add_argument("--merge", type=Path)
    offline.add_argument("files", nargs="+", type=Path)
    for name in ("download", "review", "submit", "reconcile"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--account", required=True)
        if name != "reconcile":
            cmd.add_argument("--inputs", required=True, type=Path)
        if name in ("review", "submit"):
            cmd.add_argument("--csv", type=Path, required=True)
        if name in ("submit", "reconcile"):
            cmd.add_argument("--intent", required=True)
            cmd.add_argument("--wait", type=int, default=0)
        if name == "submit":
            cmd.add_argument("--confirm-once", action="store_true", required=True)
    return parser


def _channels(args):
    from .web_channel import WebChannel

    yield ApiChannel(args.profile)
    for name in ("embedded", "desktop"):
        binding = getattr(args, name)
        if binding:
            yield WebChannel(name, endpoint=binding[0], target_id=binding[1])


def _probe(channels, slug, account):
    expected = identity(account)
    results = {}
    for ch in channels:
        try:
            status = ch.probe(slug)
            match = identity(status["account"]) == expected
            results[ch.name] = (
                {
                    "match": True,
                    "entered": status["entered"],
                    "remaining": status["remaining"],
                }
                if match
                else {"match": False}
            )
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            results[ch.name] = {"unavailable": True}
    return results


def _ledger():
    home = resolve_project_runtime_home(Path(__file__).resolve().parents[3])
    return home / "kaggle-submissions" / "pilot-v1.json"


def run(args):
    slug = competition.parse_link(args.url)
    action = args.action
    if action == "inspect":
        return discover(slug, args.profile)
    if slug not in competition.SUPPORTED:
        raise ValueError("此赛题仅支持读取公开资料")
    if action == "board":
        return ApiChannel(args.profile).ranking(slug, args.team)
    if action == "probe":
        return _probe(_channels(args), slug, args.account)
    if action == "rules":
        browser = next((c for c in _channels(args) if c.name != "api"), None)
        if not browser:
            raise ValueError("请绑定已打开 Kaggle 的内置或桌面浏览器页面")
        browser.open_rules(slug)
        return {
            "channel": browser.name,
            "status": "awaiting_operator",
            "url": f"https://www.kaggle.com/competitions/{slug}/rules",
        }
    if slug != competition.SANTA:
        raise ValueError("此执行入口仅处理 Santa 2026，不改变其他比赛原有流程")
    if action == "evaluate":
        return santa_study.evaluate_files(
            args.puzzles, args.files, args.merge, args.practice
        )
    if action in {"submit", "reconcile"}:
        if not 0 <= args.wait <= 900 or not re.fullmatch(r"[0-9a-f]{64}", args.intent):
            raise ValueError("无效的授权摘要或等待时间")
        dispatch = Dispatch(_ledger(), _channels(args))
    if action != "reconcile":
        snapshot = reader.fetch_snapshot(slug, profile=args.profile)
        if action == "download":
            return santa_study.acquire(
                args.inputs, snapshot, ApiChannel(args.profile), args.account
            )
        raw = args.csv.read_bytes()
        candidate = santa_study.review(args.inputs, snapshot, raw, args.account)
        if action == "review":
            return candidate.preview()
        if (
            not args.confirm_once
            or os.getenv("VIBELUTION_KAGGLE_WRITER") != args.profile
        ):
            raise PermissionError("写通道未明确启用")
        row = dispatch.send_once(candidate, raw, args.account, args.intent)
        if not args.wait or row["status"] not in receipts.PENDING:
            return row
    end = time.monotonic() + args.wait
    while True:
        row = dispatch.reconcile(args.intent, args.account)
        if row["status"] not in receipts.PENDING or time.monotonic() >= end:
            return row
        time.sleep(min(15, max(0, end - time.monotonic())))


def main():
    args = _parser().parse_args()
    try:
        result = run(args)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        raise SystemExit(
            f"操作未完成 ({type(exc).__name__})。请先核对账号、赛题、文件与既有回执。"
        ) from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
