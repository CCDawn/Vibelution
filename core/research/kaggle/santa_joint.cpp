// Whole-program search. An equation is usable in any legal orientation, but an
// operand must have been finalized before a consumer. Only the union of the
// chosen target ancestries is charged. The caller allocates registers and replays.
#include <algorithm>
#include <bitset>
#include <cstdint>
#include <cmath>
#include <queue>
#include <random>
#include <unordered_map>
#include <vector>

namespace {
using Value = std::int64_t;
struct Edge { int x, y, result, op; };
struct Point {
    Value value;
    bool input, goal;
    std::vector<Edge> uses;
};
struct Search {
    Value cap;
    std::mt19937 rng;
    std::vector<Point> nodes;
    std::unordered_map<Value, int> ids;
    std::vector<int> goals, widths;
    std::vector<Edge> best;
    int bound;
    bool share;

    void add(Value n, bool input, bool goal) {
        if (!ids.emplace(n, nodes.size()).second) return;
        if (goal && !input) goals.push_back(nodes.size());
        nodes.push_back({n, input, goal, {}});
    }

    // A helper needs two distinct relations: a way to produce it and a way
    // to use it on another path. Never multiply before checking the bound.
    void expand(bool exchange = false, int poolLimit = 256) {
        struct Pair { Value value; int i, j; };
        std::vector<Pair> pairs;
        int n = nodes.size();
        for (int i=0; i<n; ++i) for (int j=0; j<=i; ++j) {
            Value a=nodes[i].value, b=nodes[j].value;
            if (a < b) std::swap(a,b);
            auto put = [&](Value t) {
                if (t && t <= cap && !ids.count(t)) pairs.push_back({t,i,j});
            };
            put(a+b);
            put(a-b);
            if (a <= cap/b) put(a*b);
            if (a%b == 0) put(a/b);
        }
        std::sort(pairs.begin(),pairs.end(),[](auto a,auto b){return a.value<b.value;});
        std::vector<std::pair<int,Value>> options;
        for (size_t i=0, j; i<pairs.size(); i=j) {
            int rank=0;
            bool other=false;
            for (j=i; j<pairs.size() && pairs[i].value==pairs[j].value; ++j) {
                auto [_,a,b]=pairs[j];
                other |= a!=pairs[i].i || b!=pairs[i].j;
                rank=std::max(rank, a + 30*(nodes[a].goal || nodes[b].goal));
            }
            if (exchange) {
                // A helper may also be doubled or squared to reach an old value.
                Value v = pairs[i].value;
                other |= ids.count(v+v) || (v <= cap/v && ids.count(v*v));
                if (share) rank += 10 * std::min<int>(20, j-i);
                for (int w : widths) if (v % w == 0) rank += 8;
            }
            if (!other) continue;
            rank += std::min<int>(8,j-i)*5 + rng()%n;
            for (int w:widths) if (pairs[i].value==w) rank+=n;
            options.push_back({rank,pairs[i].value});
        }
        std::sort(options.rbegin(),options.rend());
        int limit=exchange ? poolLimit : std::min(n,share ? 120 : 56);
        for (auto [_,v]:options) {
            if (!limit--) break;
            add(v,false,false);
        }
    }

    void connect(int single = 0) {
        auto edge=[&](int a,int b,int t,int op) {
            if (nodes[t].input || t==a || t==b) return;
            // A one-helper proof cannot depend on a second new value.
            if (single && t>=single && (a>=single || b>=single)) return;
            Edge e{a,b,t,op};
            nodes[a].uses.push_back(e);
            if (a!=b) nodes[b].uses.push_back(e);
        };
        for (int i=0; i<int(nodes.size()); ++i) {
          // Only old-old, old-new and self products/sums for the wider pool.
          int last = single ? std::min(i, single) : i;
          for (int k=0; k<=last; ++k) {
            int j = k == last ? i : k;
            Value a=nodes[i].value, b=nodes[j].value;
            auto relation=[&](Value value,int op) {
                auto it=ids.find(value);
                if (it==ids.end()) return;
                int t=it->second;
                edge(i,j,t,op);
                edge(t,i,j,op=='+' ? '-' : '/');
                if (i!=j) edge(t,j,i,op=='+' ? '-' : '/');
            };
            relation(a+b,'+');
            if (a<=cap/b) relation(a*b,'*');
          }
        }
    }

    void optimize(const std::vector<Edge>& seed, int trials, bool mix) {
        int n=nodes.size();
        std::vector<Edge> current=seed, ordered, selected(n), preferred(n), original(n);
        for (auto e:seed) original[e.result]=e;
        // Start each repair from a previously accepted path. Removing a value
        // invalidates all consumers, not just a single target's expression.
        std::vector<int> removable;
        for (auto e:seed) if (!nodes[e.result].goal) removable.push_back(e.result);
        if (removable.empty()) return;  // one instruction per required result
        std::shuffle(removable.begin(),removable.end(),rng);
        int diversity=0;
        // Single exclusions identify the dispensable seed nodes in this pool.
        // Feasible cuts can be accumulated even when their first repair costs
        // more. Only save fully reconnected, non-regressing programs.
        std::vector<int> viable;
        std::vector<bool> blocked(n);
        int remaining=0;
        std::vector<int> cost(n), price(n), active(n), uses(n), done(n), keep(n);
        // Rebuild every affected output, including other consumers of the
        // same value. Equal-size walks can unlock a cheaper joint replacement.
        for (int step=0; step<trials; ++step) {
            if (step%24==0) current=best.empty() || step%96==0 ? seed : best;
            std::fill(active.begin(),active.end(),0);
            std::fill(uses.begin(),uses.end(),0);
            for (auto e:current) {
                active[e.result]=1;
                preferred[e.result]=e;
                ++uses[e.x]; ++uses[e.y];
            }
            const int width=widths[step%widths.size()];
            const bool anchor = step%4!=0;
            for (int i=0; i<n; ++i) {
                price[i]=active[i] ? 5+rng()%width : 24+rng()%24;
                if (nodes[i].goal || (share && uses[i]>1)) price[i]=1;
                if (anchor && active[i]) price[i]=0;
            }
            // Sweep every eligible original value once. Then cut two
            // related results or two distant results in the evolving path.
            int first=removable[step%removable.size()], second=-1;
            bool sweep = step<int(removable.size());
            if (mix && !sweep) {
                if (viable.empty()) break; // Every seed value is mandatory.
                if (!remaining) {
                    std::fill(blocked.begin(),blocked.end(),false);
                    remaining=width;
                    std::shuffle(viable.begin(),viable.end(),rng);
                }
                --remaining;
                first=viable[step%viable.size()];
                if (blocked[first]) continue;
            } else if (!sweep && !current.empty()) {
                int at=rng()%current.size();
                auto pick=[&](int pos) {
                    int k=current[pos%current.size()].result;
                    return nodes[k].goal ? -1 : k;
                };
                int k=pick(at);
                if (k>=0) first=k;
                if (step%3) {
                    second=pick(at+1+rng()%(step%2 ? width : current.size()));
                }
            }
            // A replacement can introduce an extra value while replacing two
            // old ones. Favor helpers on some passes to escape a local tie.
            if (step%3==1) {
                for (int i=0;i<n;++i) if (!active[i]) price[i]=1+rng()%width;
            }
            using Item = std::pair<int,int>;
            std::priority_queue<Item,std::vector<Item>,std::greater<Item>> queue;
            std::fill(cost.begin(),cost.end(),10000000);
            std::fill(done.begin(),done.end(),0);
            for (int i=0;i<n;++i) if (nodes[i].input) {
                cost[i]=0;
                queue.emplace(0,i);
            }
            ordered.clear();
            while (!queue.empty()) {
                auto [c,x]=queue.top(); queue.pop();
                if (done[x]) continue;
                done[x]=1;
                if (!nodes[x].input) ordered.push_back(selected[x]);
                for (auto e:nodes[x].uses) {
                    int k=e.result;
                    if (k==first || k==second || (mix && blocked[k]) || done[k] || !done[e.x] || !done[e.y]) continue;
                    int other=e.x==x ? e.y : e.x;
                    int extra=(e.x==e.y || (share && uses[other]>1)) ? 0 : cost[other]/4;
                    int candidate=c+price[k]+extra;
                    if (anchor) {
                        const auto &old=preferred[k];
                        bool same=active[k] && old.op==e.op &&
                            ((old.x==e.x && old.y==e.y) ||
                             ((e.op=='+' || e.op=='*') && old.x==e.y && old.y==e.x));
                        candidate=c+price[k]+(same ? 0 : 1+int(rng()%width));
                    }
                    if (candidate<cost[k]) {
                        cost[k]=candidate;
                        selected[k]=e;
                        queue.emplace(candidate,k);
                    }
                }
            }
            // Hard exclusions can make a target unreachable. A partial
            // program must never become a seed, let alone a reported result.
            if (std::any_of(goals.begin(),goals.end(),[&](int g){return !done[g];})) continue;
            if (mix) {
                if (sweep) viable.push_back(first);
                else blocked[first]=true;
            }
            std::fill(keep.begin(),keep.end(),0);
            for (int g:goals) keep[g]=1;
            for (auto it=ordered.rbegin(); it!=ordered.rend(); ++it)
                if (keep[it->result]) keep[it->x]=keep[it->y]=1;
            ordered.erase(std::remove_if(ordered.begin(),ordered.end(),
                          [&](auto e){return !keep[e.result];}),ordered.end());
            if (ordered.size()<=size_t(bound) && (best.empty() || ordered.size()<=best.size())) {
                int changed=0;
                for (auto e:ordered) {
                    auto a=original[e.result];
                    if (e.op!=a.op || !((a.x==e.x && a.y==e.y) ||
                        ((e.op=='+' || e.op=='*') && a.x==e.y && a.y==e.x))) ++changed;
                }
                if (ordered.size()<best.size() || (best.empty() && ordered.size()<size_t(bound)) ||
                    changed>diversity) {
                    best=ordered;
                    diversity=changed;
                }
            }
            if (ordered.size()<=current.size() || (step%7==0 && ordered.size()==current.size()+1))
                current=ordered;
        }
    }
};
#include "santa_exchange.hpp"
#include "santa_pressure.hpp"
#include "santa_cones.hpp"
} // namespace

// The input is a replayed, topologically ordered table: value, goal, lhs, rhs, op.
// All storage is local to this call. No pointers are retained.
extern "C" int rebuild(const Value *rows,int size,int inputs,Value cap,const int *widths,
                       int count,int flags,int trials,const Value *pool,int extra,Value *result, Value *stats) {
    if (extra<0 || extra>256 || (extra && !pool) || inputs<1 || inputs>=size || size>368 || count<1 || count>6 || cap<1 ||
        cap>1000000000000000000LL || trials<1 || trials>4096) return -1;
    try {
        Search s{};
        s.cap=cap; s.share=flags&1; s.bound=size-inputs;
        std::vector<Edge> seed;
        unsigned random=123;
        for (int i=0; i<size; ++i) {
            const auto *r=rows+5*i;
            if (r[0]<=0 || r[0]>cap || s.ids.count(r[0])) return -1;
            if (i>=inputs) {
                if (r[2]<0 || r[2]>=i || r[3]<0 || r[3]>=i) return -1;
                seed.push_back({int(r[2]),int(r[3]),i,int(r[4])});
            }
            random=random*31+unsigned(r[0]);
            s.add(r[0],i<inputs,r[1]);
        }
        for (int i=0;i<count;++i) {
            if (widths[i]<2 || widths[i]>32) return -1;
            s.widths.push_back(widths[i]);
            random=31*random+widths[i];
        }
        for (int i=0; i<extra; ++i) {
            if (pool[i]<1 || pool[i]>cap) return -1;
            s.add(pool[i],false,false);
        }
        s.rng.seed(random+flags);
        int mode = flags >> 2;
        if (flags < 0 || mode > 8 || (mode && extra) || !stats) return -1;
        if (mode < 6 && (mode || (flags&2)))
            s.expand(mode != 0, mode == 4 ? 4096 : mode == 5 ? 384 : 256);
        if (mode != 8) s.connect(mode==4 ? size : 0);
        if (mode == 8) Cones(s,seed,stats).run(trials);
        else if (mode >= 6) relieve(s, seed, mode == 7, trials, stats);
        else if (mode) Exchange(s,size,mode,trials,stats).run();
        else s.optimize(seed,trials,extra>0);
        int written=0;
        for (auto e:s.best) {
            result[written++]=s.nodes[e.result].value;
            result[written++]=e.op;
            result[written++]=s.nodes[e.x].value;
            result[written++]=s.nodes[e.y].value;
        }
        return int(s.best.size());
    } catch (...) { return -1; }
}
