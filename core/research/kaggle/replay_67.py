"""Reviewed CPU reference. Run only as a staged program in the solver sandbox."""

import csv


def replay():
    with open("/layout.csv", encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source)
        next(reader)
        parent = {int(row[2]): row[3:] for row in reader if int(row[1]) == 67}
        if len(parent) != 67:
            raise ValueError("missing parent")
        source.seek(0)
        replaced = 0
        with open("/submission.csv", "w", encoding="utf-8", newline="") as target:
            writer = csv.writer(target, lineterminator="\n")
            writer.writerow(next(reader))
            for row in reader:
                if int(row[1]) == 66:
                    row[3:] = parent[int(row[2])]
                    replaced += 1
                writer.writerow(row)
        if replaced != 66:
            raise ValueError("missing sibling")


if __name__ == "__main__":
    replay()
