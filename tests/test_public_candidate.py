import json
import pytest
from scripts import check_public_candidate as public


@pytest.mark.parametrize("change,expected", [
    ("", "preflight_passed"), ("base other", "unexpected_history"),
    ("private", "private_or_unknown_path"), ("unexpected", "unreviewed_paths"),
    ("content", "review_sensitive_content"), ("binary", "binary_changes"),
    ("link", "unsupported_file_mode"), ("older", "version_regression"),
])
def test_read_only_export_check(monkeypatch, change, expected):
    name = "experiments/samples.json" if change == "private" else "web/example.ts"

    def git(*args):
        if args[0] == "rev-parse":
            return args[-1].split("^")[0]
        if args[0] == "show":
            if "--format=%P" in args:
                return change if change == "base other" else "base"
            if "--format=%B" in args:
                return "export"
            version = "1.0.0" if change == "older" and args[-1].startswith("export:") else "1.0.1"
            if args[-1].endswith(":VERSION"):
                return version
            return json.dumps({"version": version, "packages": {"": {"version": version}}})
        assert args[0] == "diff"
        return {"-z":name + "\0", "--raw":":100644 " + ("120000" if change == "link" else "100644"),
                "--numstat":"-\t-\tfile" if change == "binary" else "1\t0\tfile",
                "-U0":"+/home/example/local" if change == "content" else "+title"}[args[-1]]

    monkeypatch.setattr(public, "git", git)
    assert public.check("base", "export", set() if change == "unexpected" else {name}) == expected
