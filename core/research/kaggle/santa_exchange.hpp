// Included beside Search. Each bit asks "can this value still be constructed
// when old node i is missing?" Use the least fixed point, never a cyclic proof.
struct Exchange {
    using Cuts = std::bitset<368>;
    Search &s;
    int old, mode, budget;
    std::vector<std::vector<Edge>> produces;
    std::vector<Cuts> base, reach;
    std::vector<int> queue, candidates;
    std::vector<bool> pending;
    Cuts removable;
    int first = -1, second = -1;

    Exchange(Search &search, int size, int strategy, int trials)
        : s(search), old(size), mode(strategy), budget(trials),
          produces(s.nodes.size()), base(s.nodes.size()), pending(s.nodes.size()) {
        for (int i = 0; i < old; ++i)
            if (!s.nodes[i].input && !s.nodes[i].goal) removable.set(i);
        for (int i = 0; i < int(s.nodes.size()); ++i)
            for (auto e : s.nodes[i].uses)
                if (e.x == i) produces[e.result].push_back(e);
    }

    bool allowed(Edge e) const {
        auto enabled = [&](int x) { return x < old || x == first || x == second; };
        if (!enabled(e.x) || !enabled(e.y) || !enabled(e.result)) return false;
        if (e.result < old) return true;
        if (mode == 2 && e.result == second) return e.x == first || e.y == first;
        return e.x < old && e.y < old;
    }

    void enqueue(int x) {
        if (!pending[x]) {
            queue.push_back(x);
            pending[x] = true;
        }
    }

    void relax(Edge e) {
        if (!allowed(e)) return;
        const int k = e.result;
        Cuts more = reach[e.x] & reach[e.y] & ~reach[k];
        if (k < old) more.reset(k);
        if (more.any()) {
            reach[k] |= more;
            enqueue(k);
        }
    }

    void close() {
        for (size_t i = 0; i < queue.size(); ++i) {
            const int x = queue[i];
            pending[x] = false;
            for (auto e : s.nodes[x].uses) relax(e);
        }
        queue.clear();
    }

    // Single-cut reachability is only necessary. Construct an actual
    // topological witness with all omissions enforced at the same time.
    bool witness(int a, int b, int c) {
        std::vector<bool> done(s.nodes.size()), live(s.nodes.size());
        std::vector<Edge> steps;
        queue.clear();
        for (int i = 0; i < old; ++i) if (s.nodes[i].input) {
            done[i] = true;
            queue.push_back(i);
        }
        for (size_t i = 0; i < queue.size(); ++i) {
            for (auto e : s.nodes[queue[i]].uses) {
                int k = e.result;
                if (done[k] || k == a || k == b || k == c ||
                    !done[e.x] || !done[e.y] || !allowed(e)) continue;
                done[k] = true;
                queue.push_back(k);
                steps.push_back(e);
            }
        }
        queue.clear();
        for (int g : s.goals) {
            if (!done[g]) return false;
            live[g] = true;
        }
        for (auto it = steps.rbegin(); it != steps.rend(); ++it)
            if (live[it->result]) live[it->x] = live[it->y] = true;
        if (!live[first] || (second >= 0 && !live[second])) return false;
        steps.erase(std::remove_if(steps.begin(), steps.end(),
                    [&](Edge e) { return !live[e.result]; }), steps.end());
        if (int(steps.size()) >= s.bound) return false;
        s.best = std::move(steps);
        return true;
    }

    Cuts screen(int u, int v) {
        first = u; second = v;
        reach = base;
        for (auto e : produces[u]) relax(e);
        if (v >= 0) for (auto e : produces[v]) relax(e);
        close();
        Cuts possible = removable;
        for (int g : s.goals) possible &= reach[g];
        return possible;
    }

    bool attempt(int u, int v) {
        Cuts possible = screen(u, v);
        if (possible.count() < (v < 0 ? 2u : 3u)) return false;

        candidates.clear();
        for (int x = 0; x < old; ++x)
            if (possible[x]) candidates.push_back(x);
        std::shuffle(candidates.begin(), candidates.end(), s.rng);
        int quota = std::min(budget, 24);
        for (int i = 1; i < int(candidates.size()); ++i)
            for (int j = 0; j < i; ++j)
                for (int k = (v < 0 ? -1 : i + 1); k < int(candidates.size()); ++k) {
                    if (!quota--) return false;
                    --budget;
                    if (witness(candidates[i], candidates[j], k < 0 ? -1 : candidates[k])) return true;
                    if (v < 0) break;
                }
        return false;
    }

    void run() {
        reach = base;
        for (int i = 0; i < old; ++i) if (s.nodes[i].input) {
            reach[i] = removable;
            enqueue(i);
        }
        close();
        base = reach;
        int remaining = budget;
        const int n = int(s.nodes.size());
        if (mode == 4) {
            // Rank by how many individual omissions still permit all outputs.
            // Neither a large mask nor two feasible single cuts prove joint savings.
            std::vector<std::pair<int,int>> ranked;
            for (int i = old; i < n; ++i) {
                int count = int(screen(i, -1).count());
                if (count >= 2) ranked.emplace_back(-count, i);
            }
            std::sort(ranked.begin(), ranked.end());
            for (auto row : ranked) {
                if (budget <= 0 || attempt(row.second, -1)) return;
            }
        } else if (mode == 1) {
            for (int i = old; i < n && budget > 0; ++i)
                if (attempt(i, -1)) return;
        } else if (mode == 2) {
            // The second helper consumes the first in one operation.
            for (int i = old; i < n; ++i) {
                std::vector<bool> seen(n);
                for (auto e : s.nodes[i].uses) if (e.result >= old && !seen[e.result]) {
                    if (budget <= 0 || remaining-- <= 0) return;
                    seen[e.result] = true;
                    if (attempt(i, e.result)) return;
                }
            }
        } else {
            // Independent producers must both survive target pruning.
            for (int i = old + 1; i < n; ++i) for (int j = old; j < i; ++j) {
                if (budget <= 0 || remaining-- <= 0) return;
                if (attempt(i, j)) return;
            }
        }
    }
};
