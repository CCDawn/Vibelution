"""Read-only preflight of a single reviewed export on top of the public commit.

Supply a file listing the exact reviewed paths, one per line. No network,
checkout, history rewrite, staging, upload, or printing matched content.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

SENSITIVE_PATH = re.compile(
    r"(^|/)(?:\.env|\.runtime|outputs?|logs?|datasets?|experiments?|checkpoints?|"
    r"research|kaggle|credentials?|secrets?)(?:[./_-]|$)|(?:santa|squares|dawn)", re.I)
SENSITIVE_TEXT = re.compile(
    r"/(?:home|Users)/|[A-Z]:[\\/]Users[\\/]|-----BEGIN .*PRIVATE KEY|"
    r"github_pat_|ghp_[a-z0-9]{20,}|(?:api[_-]?key|password|token)\s*[:=]\s*['\"][^'\"]{12,}|"
    r"实验结果|训练集|测试集|数据集|(?:kaggle|santa|holdout|checkpoint)[-/\\]", re.I)


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], stderr=subprocess.DEVNULL).decode("utf-8")


def version(revision: str):
    value = git("show", revision + ":VERSION").strip()
    web = json.loads(git("show", revision + ":web/package.json"))
    lock = json.loads(git("show", revision + ":web/package-lock.json"))
    if not re.fullmatch(r"\d+\.\d+\.\d+", value) or not (
        value == web["version"] == lock["version"] == lock["packages"][""]["version"]
    ):
        raise ValueError("version mismatch")
    return tuple(map(int, value.split(".")))


def check(base: str, candidate: str, reviewed: set[str]) -> str:
    base, candidate = [git("rev-parse", "--verify", "--end-of-options", rev + "^{commit}").strip()
                       for rev in (base, candidate)]
    if git("show", "-s", "--format=%P", candidate).strip() != base:
        return "unexpected_history"
    args = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", base, candidate)
    paths = set(git(*args, "--name-only", "-z").split("\0")[:-1])
    if not paths or paths != reviewed:
        return "unreviewed_paths"
    if any(SENSITIVE_PATH.search(name) or name != "VERSION" and not re.search(
            r"\.(?:py|md|ts|tsx|css|js|mjs|json|html|ps1)$", name) for name in paths):
        return "private_or_unknown_path"
    if any(row.split()[1] != "100644" for row in git(*args, "--raw").splitlines()):
        return "unsupported_file_mode"
    if any(row.startswith("-\t") for row in git(*args, "--numstat").splitlines()):
        return "binary_changes"
    if version(candidate) < version(base):
        return "version_regression"
    changes = git("show", "-s", "--format=%B", candidate) + "\n" + "\n".join(
        line[1:] for line in git(*args, "-U0").splitlines() if line.startswith("+"))
    return "review_sensitive_content" if SENSITIVE_TEXT.search(changes) else "preflight_passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("candidate")
    parser.add_argument("--reviewed", type=Path, required=True)
    args = parser.parse_args()
    try:
        outcome = check(args.base, args.candidate, set(args.reviewed.read_text(encoding="utf-8").splitlines()))
    except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError):
        outcome = "unverified_candidate_or_version"
    print(outcome)
    return int(outcome != "preflight_passed")


if __name__ == "__main__":
    raise SystemExit(main())
