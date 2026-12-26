// Native CPU comparison for the optional CUDA experiment. No chemistry verdicts.
#include <algorithm>
#include <cstdint>

extern "C" void bond_bound(const std::int32_t *hist, const std::int32_t *pairs,
                           std::int32_t *out, int n, int width, int threads) {
#pragma omp parallel for schedule(static) num_threads(threads) if (threads > 1)
    for (int k = 0; k < n; ++k) {
        const auto *left = hist + pairs[2 * k] * width;
        const auto *right = hist + pairs[2 * k + 1] * width;
        int shared = 0;
#pragma omp simd reduction(+ : shared)
        for (int j = 0; j < width; ++j)
            shared += std::min(left[j], right[j]);
        out[k] = shared;
    }
}
