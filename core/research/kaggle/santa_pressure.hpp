// Start with a complete dependence order, not a prefix that might dead-end.
// Count a write slot even for a final-use output. The last consumer may
// overwrite its operand. Unused subgraphs are charged only if they are live.
struct Occupancy {
    int peak = 0, first = 0, blocked = 0;
    Value cost = 0;
};

static Occupancy measure(const Search &s, const std::vector<Edge> &path,
                         std::vector<Edge> *keep = nullptr) {
    bool live[368]{};
    Occupancy out;
    int count = 0;
    for (int j = int(path.size()) - 1; j >= 0; --j) {
        Edge e = path[j];
        if (!live[e.result] && !s.nodes[e.result].goal) continue;
        if (keep) keep->push_back(e);
        count -= live[e.result];
        live[e.result] = false;
        const int slots = count + 1;
        out.peak = std::max(out.peak, slots);
        if (slots > 48) {
            ++out.blocked;
            out.first = j + 1;
            out.cost += (slots - 48) * (slots - 48) * 100;
        }
        out.cost += std::max(0, slots - 45);
        for (int src : {e.x, e.y}) {
            count += !live[src];
            live[src] = true;
        }
    }
    if (keep) std::reverse(keep->begin(), keep->end());
    return out;
}

static void relieve(Search &s, const std::vector<Edge> &seed, bool rewire,
                    int trials, Value *stats) {
    auto best = measure(s, seed);
    stats[0] = best.peak;
    stats[1] = best.first;
    stats[2] = best.blocked;
    auto saved = seed;
    const int n = int(seed.size());
    std::vector<std::vector<Edge>> alternatives(s.nodes.size());
    if (rewire) {
        for (int i = 0; i < int(s.nodes.size()); ++i)
            for (Edge e : s.nodes[i].uses)
                if (e.x == i) alternatives[e.result].push_back(e);
    }
    const int budget = std::min(trials, 1024) * 2048;
    // Reheat from the best full order. Moves slide one producer over a
    // contiguous group of independent operations. No out-of-order inputs.
    for (int start = 0; start < budget && best.blocked; start += 32768) {
        auto path = saved;
        auto current = best;
        for (int t = 0; t < 32768 && start+t < budget && best.blocked; ++t) {
            int from = s.rng() % n;
            if (s.share && s.rng() % 3 == 0)
                from = std::clamp(current.first - 1 + int(s.rng() % 25) - 12, 0, n-1);
            const Edge original = path[from];
            int to = from;
            if (rewire && s.rng() % 4 == 0) {
                const auto &options = alternatives[original.result];
                if (options.size() < 2) continue;
                const Edge e = options[s.rng() % options.size()];
                if (std::any_of(path.begin()+from, path.end(), [e](Edge item) {
                    return item.result == e.x || item.result == e.y;
                })) continue;
                if (original.x == e.x && original.y == e.y && original.op == e.op) continue;
                path[from] = e;
                ++stats[6];
            } else if (s.rng() & 1u) {
                while (to > 0 && path[to-1].result != original.x &&
                       path[to-1].result != original.y) --to;
                if (to == from) continue;
                to += s.rng() % (from-to);
                std::rotate(path.begin()+to, path.begin()+from, path.begin()+from+1);
            } else {
                while (to+1 < n && path[to+1].x != original.result &&
                       path[to+1].y != original.result) ++to;
                if (to == from) continue;
                to -= s.rng() % (to-from);
                std::rotate(path.begin()+from, path.begin()+from+1, path.begin()+to+1);
            }
            ++stats[5];
            auto next = measure(s, path);
            if (!next.blocked || next.cost < best.cost) {
                best = next;
                saved = path;
            }
            const double temperature = 0.8 + (start/32768 % 3 == 0 ? 12.0 : 45.0)
                                              * (1.0 - t/32768.0);
            if (next.cost <= current.cost ||
                s.rng() < std::mt19937::max() * std::exp((current.cost-next.cost)/temperature)) {
                current = next;
            } else {
                if (to < from)
                    std::rotate(path.begin()+to, path.begin()+to+1, path.begin()+from+1);
                if (to > from)
                    std::rotate(path.begin()+from, path.begin()+to, path.begin()+to+1);
                path[from] = original;
            }
        }
    }
    stats[3] = best.peak;
    stats[4] = best.blocked;
    stats[7] = best.first;
    if (!best.blocked) measure(s, saved, &s.best);
}
