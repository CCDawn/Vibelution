"""C++ authoring adapter. Treat every solver output as an untrusted register program."""

import csv
import io
import json
import time

from core.research.autonomy import native

from . import santa
from .channels import digest

HEADER = """
#include <bits/stdc++.h>
using namespace std;
using ll = long long;
struct Op { char op; int a,b,d; };
using Program=vector<Op>;
struct Puzzle {
    int id, cases; ll limit;
    vector<ll> start, targets;
    Program base, peer, tie;
    char arm; vector<int> radices; bool reuse, desc, pilot;
};
Program solve(const Puzzle&);
"""
DRIVER = """
int main(){
    ios::sync_with_stdio(false);
    Puzzle p; int count;
    auto read=[](auto& v){int n;cin>>n; v.resize(n); for(auto &x:v)cin>>x;};
    auto program=[](Program& v){int n;cin>>n;v.resize(n);for(auto &x:v)cin>>x.op>>x.a>>x.b>>x.d;};
    cin>>count>>p.arm>>p.reuse>>p.desc>>p.pilot;
    read(p.radices);
    p.cases=count;
    while(count--){
        cin>>p.id>>p.limit;
        read(p.start);read(p.targets);program(p.base);program(p.peer);program(p.tie);
        if(!cin)return 2;
        auto ans=solve(p);
        cout<<p.id<<" "<<ans.size();
        for(auto s:ans)cout<<" "<<s.op<<" "<<s.a<<" "<<s.b<<" "<<s.d;
        cout<<"\\n";
    }
}
"""


def programs(data):
    return {
        int(k[-4:]): v
        for k, (v,) in santa._rows(
            data, santa._PROGRAM_HEADER, santa._SCORED_IDS, "submission"
        )
    }


def csv_bytes(cells):
    buf = io.StringIO(newline="")
    out = csv.writer(buf)
    out.writerow(santa._PROGRAM_HEADER)
    out.writerows((key, cells[i]) for i, key in enumerate(santa._SCORED_IDS, 1))
    return buf.getvalue().encode()


def dataset(puzzles, base, peer=None, tie=None):
    parsed = santa._puzzles(puzzles, practice=False)
    originals = programs(base)
    extra = programs(peer) if peer else {}
    ties = programs(tie) if tie else {}
    return {
        i: (parsed[k], originals[i], extra.get(i, "[]"), ties.get(i, "[]"))
        for i, k in enumerate(santa._SCORED_IDS, 1)
    }


def _vec(items):
    return " ".join(map(str, [len(items), *items]))


def _program(cell):
    steps = json.loads(cell)
    return _vec([" ".join(map(str, step)) for step in steps])


def _input(rows, arm, plan, pilot):
    lines = [
        f"{len(rows)} {arm} {int(plan['reuse'])} {int(plan['order'] == 'desc')} {int(pilot)} "
        + _vec(plan["radices"])
    ]
    for i, (p, base, peer, tie) in rows.items():
        lines.append(
            f"{i} {p.limit} "
            + _vec(p.starting)
            + " "
            + _vec(sorted(p.targets))
            + " "
            + _program(base)
            + " "
            + _program(peer)
            + " "
            + _program(tie)
        )
    return ("\n".join(lines) + "\n").encode()


def evaluate(binary, rows, arm, plan, stopped, *, pilot=False):
    start = time.monotonic_ns()
    data = _input(rows, arm, plan, pilot)
    output, receipt = native.execute(
        binary, data, stopped, seconds=30 if pilot else 180
    )
    receipt.update(inputSha256=digest(data), binarySha256=digest(binary))
    lines = output.splitlines()
    if len(lines) != len(rows):
        raise ValueError("输出题数不符，禁止向 stdout 打印诊断")
    best, neutral = {}, {}
    saved = tied = worse = invalid = 0
    first_error = ""
    improved = []
    for (i, (p, base, _, _)), line in zip(rows.items(), lines, strict=True):
        if stopped():
            raise InterruptedError
        if len(line) > 128 * 1024:
            raise ValueError("单题输出过大")
        result = line.decode("ascii").split()
        if len(result) < 2 or result[0] != str(i) or not result[1].isdecimal():
            raise ValueError("输出题序错误")
        n = int(result[1])
        if n > santa._MAX_INSTRUCTIONS or len(result) != 2 + 4 * n:
            raise ValueError("输出长度错误")
        before = json.loads(base)
        best[i] = neutral[i] = base
        if not n:
            continue
        steps = [
            [result[j], *map(int, result[j + 1 : j + 4])]
            for j in range(2, len(result), 4)
        ]
        cell = json.dumps(steps, separators=(",", ":"))
        try:
            santa._replay(f"scored_{i:04d}", p, cell)
        except ValueError as exc:
            if pilot:
                raise
            invalid += 1
            first_error = first_error or f"{i}: {exc}"[:100]
            continue
        if n < len(before):
            improved.append(i)
            saved += len(before) - n
            best[i] = neutral[i] = cell
        elif n == len(before) and steps != before:
            neutral[i] = cell
            tied += 1
        elif n > len(before):
            worse += 1
    return (
        best,
        neutral,
        {
            "searched": len(rows),
            "receivedTies": sum(t != "[]" for _, _, _, t in rows.values()),
            "saved": saved,
            "ties": tied,
            "longer": worse,
            "invalid": invalid,
            "firstError": first_error,
            "improved": improved[:20],
        },
        receipt,
        [start, time.monotonic_ns()],
    )
