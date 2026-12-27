"""Append this driver to a model's solve function. Only run inside the CPU unit."""

import csv
import json


def _run_solver():
    with open("/layout.csv", encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source)
        header = next(reader)
        raw = list(reader)
    blocks = {}
    for _, n, sid, x, y, angle in raw:
        blocks.setdefault(int(n), {})[int(sid)] = (float(x), float(y), float(angle))
    layout = {n: [block[i] for i in range(n)] for n, block in blocks.items()}
    del blocks
    with open("/parameters.json", encoding="utf-8") as params:
        updates = globals()["solve"](layout, json.load(params)["seed"])
    if not isinstance(updates, dict):
        raise TypeError("solve must return a mapping")
    with open("/submission.csv", "w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(header)
        for row in raw:
            n, sid = map(int, row[1:3])
            if n in updates:
                if len(updates[n]) != n:
                    raise ValueError("partial block")
                row[3:] = updates[n][sid]
            writer.writerow(row)
        index = len(raw)
        for n in sorted(updates.keys() - layout.keys()):
            if len(updates[n]) != n:
                raise ValueError("partial block")
            for sid, pose in enumerate(updates[n]):
                writer.writerow((index, n, sid, *pose))
                index += 1


if __name__ == "__main__":
    _run_solver()
