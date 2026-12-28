"""Appended after validated source. Only used inside the existing Linux CPU sandbox."""

import re


def prepare(source: str, targets: list[int]) -> str:
    return (
        source
        + f"\n\n_lines = {len(source.splitlines())}\n_targets = {tuple(targets)!r}\n"
        + _DRIVER
    )


def diagnostic(data: bytes) -> str:
    if len(data) > 80:
        return ""
    match = re.fullmatch(rb"KG_DEBUG ([A-Za-z]{1,30}Error) ([0-9]{1,5})", data)
    if not match:
        return ""
    kind = match[1].decode("ascii")
    line = int(match[2])
    if line:
        return f"隔离运行报告 {kind}，请检查第 {line} 行。"
    return f"返回格式错误 {kind}，请核对目标题号、数量和每个坐标的三个值。"


_DRIVER = """
import sys as _sys

_proposal = solve


def solve(layout, seed):
    try:
        updates = _proposal(layout, seed)
        if not isinstance(updates, dict):
            raise TypeError
        for n, block in updates.items():
            if type(n) is not int or n not in _targets:
                raise KeyError
            if len(block) != n or any(len(p) != 3 for p in block):
                raise ValueError
        return updates
    except Exception as error:
        trace = _sys.exc_info()[2]
        while trace.tb_next is not None:
            trace = trace.tb_next
        line = trace.tb_lineno if trace.tb_lineno <= _lines else 0
        with open("/submission.csv", "w", encoding="ascii") as output:
            output.write(f"KG_DEBUG {type(error).__name__} {line}")
        raise SystemExit(0) from None
"""
