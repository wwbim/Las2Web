#include "gpu_octree.cuh"

#include <algorithm>
#include <array>
#include <bit>
#include <cstdint>
#include <numeric>
#include <thread>
#include <vector>

namespace las2web {

namespace {

inline uint64_t split_by_3_u21_cpu(uint32_t a) {
    uint64_t x = static_cast<uint64_t>(a) & 0x1FFFFFULL;
    x = (x | (x << 32)) & 0x1F00000000FFFFULL;
    x = (x | (x << 16)) & 0x1F0000FF0000FFULL;
    x = (x | (x << 8))  & 0x100F00F00F00F00FULL;
    x = (x | (x << 4))  & 0x10C30C30C30C30C3ULL;
    x = (x | (x << 2))  & 0x1249249249249249ULL;
    return x;
}

}  // namespace

bool cpu_morton_sort_and_lod(
    const std::vector<PointXYZ>& xyz,
    int32_t min_ix, int32_t min_iy, int32_t min_iz,
    double cube_span_int,
    unsigned num_threads,
    std::vector<uint64_t>& out_morton,
    std::vector<uint32_t>& out_orig_idx,
    std::vector<uint8_t>& out_voxel_level
) {
    const size_t n = xyz.size();
    if (n == 0) {
        out_morton.clear();
        out_orig_idx.clear();
        out_voxel_level.clear();
        return true;
    }

    const unsigned nt = std::max(1u, std::min(num_threads, static_cast<unsigned>(std::max<size_t>(1, n / 50000))));
    const double inv_cube = 1.0 / (cube_span_int > 1.0 ? cube_span_int : 1.0);
    constexpr double kGridScale = static_cast<double>(1u << 21);
    constexpr uint32_t kMaxCoord = (1u << 21) - 1u;

    struct KV {
        uint64_t key;
        uint32_t val;
    };
    std::vector<KV> kv(n);

    // 1. Compute 63-bit Morton codes in parallel (matches compute_morton63_potree_kernel exactly)
    {
        const size_t chunk = (n + nt - 1) / nt;
        std::vector<std::thread> workers;
        workers.reserve(nt);
        for (unsigned ti = 0; ti < nt; ++ti) {
            workers.emplace_back([&, ti]() {
                const size_t i0 = static_cast<size_t>(ti) * chunk;
                const size_t i1 = std::min(n, i0 + chunk);
                for (size_t i = i0; i < i1; ++i) {
                    const PointXYZ& p = xyz[i];
                    double nx = static_cast<double>(static_cast<int64_t>(p.x) - static_cast<int64_t>(min_ix)) * inv_cube;
                    double ny = static_cast<double>(static_cast<int64_t>(p.y) - static_cast<int64_t>(min_iy)) * inv_cube;
                    double nz = static_cast<double>(static_cast<int64_t>(p.z) - static_cast<int64_t>(min_iz)) * inv_cube;
                    nx = nx < 0.0 ? 0.0 : (nx > 1.0 ? 1.0 : nx);
                    ny = ny < 0.0 ? 0.0 : (ny > 1.0 ? 1.0 : ny);
                    nz = nz < 0.0 ? 0.0 : (nz > 1.0 ? 1.0 : nz);
                    uint32_t qx = static_cast<uint32_t>(nx * kGridScale);
                    uint32_t qy = static_cast<uint32_t>(ny * kGridScale);
                    uint32_t qz = static_cast<uint32_t>(nz * kGridScale);
                    if (qx > kMaxCoord) qx = kMaxCoord;
                    if (qy > kMaxCoord) qy = kMaxCoord;
                    if (qz > kMaxCoord) qz = kMaxCoord;
                    kv[i].key = (split_by_3_u21_cpu(qx) << 2) | (split_by_3_u21_cpu(qy) << 1) | split_by_3_u21_cpu(qz);
                    kv[i].val = static_cast<uint32_t>(i);
                }
            });
        }
        for (auto& w : workers) w.join();
    }

    // 2. Parallel 8-pass 8-bit LSD radix sort (only 7 passes needed for 63-bit key -> 8 * 8 = 64 covers it,
    // wait: bits 0..62 fit in 8 passes of 8 bits, fast O(n) linear time with zero recursion).
    if (n <= 200000 || nt == 1) {
        std::sort(kv.begin(), kv.end(), [](const KV& a, const KV& b) {
            return a.key < b.key || (a.key == b.key && a.val < b.val);
        });
    } else {
        std::vector<KV> tmp(n);
        const size_t chunk = (n + nt - 1) / nt;
        std::vector<std::array<size_t, 256>> hists(nt);

        for (unsigned pass = 0; pass < 8; ++pass) {
            const unsigned shift = pass * 8;
            // Count per thread
            std::vector<std::thread> workers;
            workers.reserve(nt);
            for (unsigned ti = 0; ti < nt; ++ti) {
                workers.emplace_back([&, ti]() {
                    auto& h = hists[ti];
                    h.fill(0);
                    const size_t i0 = static_cast<size_t>(ti) * chunk;
                    const size_t i1 = std::min(n, i0 + chunk);
                    for (size_t i = i0; i < i1; ++i) {
                        h[(kv[i].key >> shift) & 0xFFu]++;
                    }
                });
            }
            for (auto& w : workers) w.join();

            // Exclusive prefix sum across buckets then threads (stable!)
            size_t running = 0;
            for (size_t b = 0; b < 256; ++b) {
                for (unsigned ti = 0; ti < nt; ++ti) {
                    size_t c = hists[ti][b];
                    hists[ti][b] = running;
                    running += c;
                }
            }

            // Scatter in parallel
            workers.clear();
            for (unsigned ti = 0; ti < nt; ++ti) {
                workers.emplace_back([&, ti]() {
                    auto& pos = hists[ti];
                    const size_t i0 = static_cast<size_t>(ti) * chunk;
                    const size_t i1 = std::min(n, i0 + chunk);
                    for (size_t i = i0; i < i1; ++i) {
                        const uint8_t b = static_cast<uint8_t>((kv[i].key >> shift) & 0xFFu);
                        tmp[pos[b]++] = kv[i];
                    }
                });
            }
            for (auto& w : workers) w.join();
            kv.swap(tmp);
        }
    }

    // 3. Unpack sorted arrays & compute exact 128^3 voxel-LOD depth in parallel
    out_morton.resize(n);
    out_orig_idx.resize(n);
    out_voxel_level.resize(n);

    {
        const size_t chunk = (n + nt - 1) / nt;
        std::vector<std::thread> workers;
        workers.reserve(nt);
        for (unsigned ti = 0; ti < nt; ++ti) {
            workers.emplace_back([&, ti]() {
                const size_t i0 = static_cast<size_t>(ti) * chunk;
                const size_t i1 = std::min(n, i0 + chunk);
                for (size_t i = i0; i < i1; ++i) {
                    const uint64_t m = kv[i].key;
                    out_morton[i] = m;
                    out_orig_idx[i] = kv[i].val;
                    if (i == 0) {
                        out_voxel_level[0] = 0;
                        continue;
                    }
                    const uint64_t diff = m ^ kv[i - 1].key;
                    if (diff == 0ULL) {
                        out_voxel_level[i] = 15;
                        continue;
                    }
                    const int highest_bit = 63 - std::countl_zero(diff);
                    if (highest_bit >= 42) {
                        out_voxel_level[i] = 0;
                        continue;
                    }
                    int lvl = (62 - highest_bit) / 3 - 6;
                    if (lvl < 0) lvl = 0;
                    if (lvl > 14) lvl = 14;
                    out_voxel_level[i] = static_cast<uint8_t>(lvl);
                }
            });
        }
        for (auto& w : workers) w.join();
    }

    return true;
}

}  // namespace las2web
