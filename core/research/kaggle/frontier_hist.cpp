// Small deterministic logistic tree ensemble. Column-major bytes, fit rows first.
// Only a prediction buffer is returned. Validation labels are never passed here.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <numeric>
#include <random>
#include <vector>

namespace {
struct Cell {
    double gradient = 0;
    double curvature = 0;
    void add(Cell v) {
        gradient += v.gradient;
        curvature += v.curvature;
    }
    double score() const { return gradient * gradient / (curvature + 12.0); }
};
struct Choice {
    double gain = 0;
    int feature = 0;
    int cut = 255; // no split, everything goes left
};
constexpr int max_leaves = 8;
using Table = std::array<std::array<Cell, 256>, max_leaves / 2>;

void scan(const uint8_t* x, const std::vector<Cell>& gradients,
          const std::vector<uint8_t>& ids, int width, int feature,
          std::array<Choice, max_leaves / 2>& choices) {
    Table hist{};
    for (size_t i = 0; i < gradients.size(); ++i)
        hist[ids[i]][x[i]].add(gradients[i]);
    for (int node = 0; node < width; ++node) {
        Cell total, left;
        for (Cell v : hist[node]) total.add(v);
        const double base = total.score();
        for (int k = 0; k < 255; ++k) {
            left.add(hist[node][k]);
            Cell right{total.gradient - left.gradient, total.curvature - left.curvature};
            if (left.curvature < 8 || right.curvature < 8) continue;
            double gain = left.score() + right.score() - base;
            if (gain > choices[node].gain)
                choices[node] = {gain, feature, k};
        }
    }
}
} // namespace

extern "C" int grow(const uint8_t* x, const int8_t* y, double* margin,
                    int n, int rows, int columns, int depth, int rounds,
                    int sample, int seed, double lr, int threads) {
    if (n <= 0 || rows <= n || columns < sample || sample <= 0 ||
        depth < 1 || depth > 3 || threads < 1 || threads > 32) return 1;
    try {
        std::mt19937 rng(seed);
        std::vector<int> index(columns);
        std::iota(index.begin(), index.end(), 0);
        std::vector<uint8_t> ids(rows);
        std::vector<Cell> gradients(n);
        std::vector<std::array<Choice, max_leaves / 2>> options(sample);
        for (int r = 0; r < rounds; ++r) {
            std::fill(ids.begin(), ids.end(), 0);
            for (int i = 0; i < n; ++i) {
                const double p = 1.0 / (1.0 + std::exp(-margin[i]));
                gradients[i] = {y[i] - p, p * (1.0 - p)};
            }
            for (int level = 0; level < depth; ++level) {
                std::shuffle(index.begin(), index.end(), rng);
                const int width = 1 << level;
                // Each work item owns one table. No floating-point reduction between threads.
                #pragma omp parallel for schedule(static) num_threads(threads) if(threads > 1)
                for (int j = 0; j < sample; ++j) {
                    options[j] = {};
                    scan(x + size_t(index[j]) * rows, gradients, ids, width, index[j], options[j]);
                }
                std::array<Choice, max_leaves / 2> best{};
                for (const auto& choices : options)
                    for (int k = 0; k < width; ++k)
                        if (choices[k].gain > best[k].gain) best[k] = choices[k];
                for (int i = 0; i < rows; ++i) {
                    auto c = best[ids[i]];
                    ids[i] = 2 * ids[i] + (x[size_t(c.feature) * rows + i] > c.cut);
                }
            }
            std::array<Cell, max_leaves> leaves{};
            for (int i = 0; i < n; ++i) leaves[ids[i]].add(gradients[i]);
            double shift[max_leaves];
            for (int k = 0; k < max_leaves; ++k) {
                const auto v = leaves[k];
                shift[k] = lr * std::clamp(v.gradient / (v.curvature + 12), -1.5, 1.5);
            }
            for (int i = 0; i < rows; ++i) margin[i] += shift[ids[i]];
        }
    } catch (...) { return 2; }
    return 0;
}
