"""C++ authoring adapter. Treat every solver output as an untrusted register program."""

import csv
import io
import json
import time

from core.research.autonomy import native

from . import santa
from .channels import digest

API = """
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
namespace slp {
    struct Rule { char op; ll a,b; }; // operands are values
    using Rules=map<ll,Rule>; // output value -> one producer
    ll calc(char op,ll a,ll b,ll limit); // invalid => 0
    Rules decode(const Puzzle&,const Program&); // valid input; omit starts
    Program emit(const Puzzle&,const Rules&); // prune, schedule, allocate; failure => {}
}
"""
HEADER = (
    API
    + """
namespace slp {
ll calc(char op,ll a,ll b,ll limit){
    if(a<=0 || b<=0 || a>limit || b>limit) return 0;
    __int128 x=a;
    switch(op){
        case '+': x+=b;break;
        case '-': x-=b;break;
        case '*': x*=b;break;
        case '/': if(a%b)return 0;x/=b;break;
        default: return 0;
    }
    return x>0 && x<=limit ? (ll)x : 0;
}
Rules decode(const Puzzle& p,const Program& ops){
    vector<ll> reg=p.start;reg.resize(48);
    Rules rules;
    for(auto [op,i,j,k]:ops){
        ll a=reg.at(i),b=reg.at(j),x=calc(op,a,b,p.limit);
        if(!x)return {};
        rules.try_emplace(x,Rule{op,a,b});
        reg.at(k)=x;
    }
    for(ll x:p.start)rules.erase(x);
    return rules;
}
Program emit(const Puzzle& p,const Rules& rules){
    map<ll,int> loc,uses;
    for(int i=0;i<(int)p.start.size();i++)loc[p.start[i]]=i;
    vector<ll> order;
    set<ll> visiting;
    auto visit=[&](auto&& self,ll x)->bool{
        if(loc.count(x))return true;
        if(!visiting.insert(x).second || !rules.count(x))return false;
        auto [op,a,b]=rules.at(x);
        if(x<=0 || calc(op,a,b,p.limit)!=x || !self(self,a) || !self(self,b))return false;
        ++uses[a];++uses[b];loc[x]=-1;order.push_back(x);
        return true;
    };
    for(ll x:p.targets)if(!visit(visit,x))return {};
    // Last uses belong to individual definitions. A legal 48-register
    // program can compute a value twice to shorten its live range.
    auto allocate=[&](const vector<ll>& seq)->Program{
        struct Life { bool keep, releaseA, releaseB; };
        vector<Life> life(seq.size());
        set<ll> live;
        for(size_t n=seq.size();n--;){
            auto [op,a,b]=rules.at(seq[n]);
            bool keep=live.erase(seq[n]);
            life[n]={keep,live.insert(a).second,live.insert(b).second};
        }
        bitset<48> busy;
        for(ll x:p.start)if(live.count(x))busy.set(loc[x]);
        Program ans;
        for(size_t n=0;n<seq.size();n++){
            ll x=seq[n];auto [op,a,b]=rules.at(x);
            int i=loc[a],j=loc[b];
            if(life[n].releaseA)busy.reset(i);
            if(life[n].releaseB)busy.reset(j);
            int k=0;while(k<48 && busy[k])++k;
            if(k==48)return {};
            ans.push_back({op,i,j,k});loc[x]=k;
            if(life[n].keep)busy.set(k);
        }
        return ans;
    };
    Program ans=allocate(order);
    if(!ans.empty()||order.empty())return ans;

    // Replay only timing hints from the incumbent. All emitted operations
    // still come from the candidate graph, including changed dependencies.
    vector<ll> reg=p.start,scheduled,split;
    reg.resize(48);
    set<ll> done(p.start.begin(),p.start.end()),hinted;
    auto place=[&](auto&& self,ll x)->void{
        if(!loc.count(x)||!done.insert(x).second)return;
        auto [op,a,b]=rules.at(x);
        self(self,a);self(self,b);scheduled.push_back(x);split.push_back(x);
    };
    for(auto [op,i,j,k]:p.base){
        ll x=calc(op,reg.at(i),reg.at(j),p.limit);
        reg.at(k)=x;
        if(!loc.count(x)||!rules.count(x))continue;
        if(!hinted.insert(x).second && !count(p.start.begin(),p.start.end(),x))
            split.push_back(x);
        else place(place,x);
    }
    for(ll x:order)place(place,x);
    if(scheduled!=order){
        ans=allocate(scheduled);
        if(!ans.empty())return ans;
    }
    if(split.size()>scheduled.size()){
        ans=allocate(split);
        if(!ans.empty())return ans;
    }

    // For new producers, choose a ready instruction that frees the most
    // inputs after its last use. Original DFS position breaks equal costs.
    auto left=uses;
    done=set<ll>(p.start.begin(),p.start.end());
    scheduled.clear();
    for(size_t n=0;n<order.size();++n){
        int cost=3;ll next=0;
        for(ll x:order){
            if(done.count(x))continue;
            auto [op,a,b]=rules.at(x);
            if(!done.count(a)||!done.count(b))continue;
            int delta=(left[x]>0)-(left[a]==1+(a==b))-(a!=b&&left[b]==1);
            if(delta<cost){cost=delta;next=x;}
        }
        if(!next)return {};
        auto [op,a,b]=rules.at(next);
        --left[a];--left[b];done.insert(next);scheduled.push_back(next);
    }
    return allocate(scheduled);
}
}
"""
)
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


def paired_rows(rows, arm):
    # Only the starting program changes. Score both against the original incumbent.
    return {
        i: (p, t if arm == "B" and t != "[]" else b, "[]", "[]")
        for i, (p, b, _, t) in rows.items()
    }


def evaluate(binary, rows, arm, plan, stopped, *, pilot=False, paired=False):
    start = time.monotonic_ns()
    inputs = paired_rows(rows, arm) if paired else rows
    data = _input(inputs, "A" if paired else arm, plan, pilot)
    output, receipt = native.execute(
        binary, data, stopped, seconds=30 if pilot else 180
    )
    receipt.update(inputSha256=digest(data), binarySha256=digest(binary))
    return score_output(
        rows, output, arm, stopped, receipt, start, pilot=pilot, paired=paired
    )


def score_output(
    rows, output, arm, stopped, receipt, start, *, pilot=False, paired=False
):
    inputs = paired_rows(rows, arm) if paired else rows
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
        elif (
            n == len(before)
            and steps != before
            and (not paired or steps != json.loads(inputs[i][1]))
        ):
            neutral[i] = cell
            tied += 1
        elif n > len(before):
            worse += 1
    return (
        best,
        neutral,
        {
            "searched": len(rows),
            "receivedTies": sum(
                t != "[]" for _, _, _, t in rows.values() if not paired or arm == "B"
            ),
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
