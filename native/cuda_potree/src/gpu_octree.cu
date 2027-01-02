#include "gpu_octree.cuh"

#include <cuda_runtime.h>
#include <cub/device/device_radix_sort.cuh>

#include <algorithm>
#include <string>

namespace las2web {

namespace {

// Spread 21 bits so each bit is separated by 2 zero bits (bits 0, 3, 6, ..., 60).
__device__ __forceinline__ uint64_t split_by_3_u21(uint32_t a) {
    uint64_t x = static_cast<uint64_t>(a) & 0x1FFFFFULL;
    x = (x | (x << 32)) & 0x1F00000000FFFFULL;
    x = (x | (x << 16)) & 0x1F0000FF0000FFULL;
    x = (x | (x << 8))  & 0x100F00F00F00F00FULL;
    x = (x | (x << 4))  & 0x10C30C30C30C30C3ULL;
    x = (x | (x << 2))  & 0x1249249249249249ULL;
    return x;
}

// Potree 2.x verified octant bit order: child_idx = (bx << 2) | (by << 1) | bz
// Top 3 bits (62..60) = depth 1 octant, ..., bits (2..0) = depth 21 octant.
__global__ void compute_morton63_potree_kernel(
    const PointXYZ* __restrict__ pts,
    uint64_t* __restrict__ morton_out,
    uint32_t* __restrict__ idx_out,
    size_t n,
    int32_t min_x, int32_t min_y, int32_t min_z,
    double inv_cube_span
) {
    size_t i = static_cast<size_t>(blockIdx.x) * blockDim.x + threadIdx.x;
    if (i >= n) return;

    const PointXYZ p = pts[i];
    constexpr double kGridScale = static_cast<double>(1u << 21);
    constexpr uint32_t kMaxCoord = (1u << 21) - 1u;

    double nx = static_cast<double>(static_cast<int64_t>(p.x) - static_cast<int64_t>(min_x)) * inv_cube_span;
    double ny = static_cast<double>(static_cast<int64_t>(p.y) - static_cast<int64_t>(min_y)) * inv_cube_span;
    double nz = static_cast<double>(static_cast<int64_t>(p.z) - static_cast<int64_t>(min_z)) * inv_cube_span;

    nx = nx < 0.0 ? 0.0 : (nx > 1.0 ? 1.0 : nx);
    ny = ny < 0.0 ? 0.0 : (ny > 1.0 ? 1.0 : ny);
    nz = nz < 0.0 ? 0.0 : (nz > 1.0 ? 1.0 : nz);

    uint32_t qx = static_cast<uint32_t>(nx * kGridScale);
    uint32_t qy = static_cast<uint32_t>(ny * kGridScale);
    uint32_t qz = static_cast<uint32_t>(nz * kGridScale);
    if (qx > kMaxCoord) qx = kMaxCoord;
    if (qy > kMaxCoord) qy = kMaxCoord;
    if (qz > kMaxCoord) qz = kMaxCoord;

    morton_out[i] = (split_by_3_u21(qx) << 2) | (split_by_3_u21(qy) << 1) | split_by_3_u21(qz);
    idx_out[i] = static_cast<uint32_t>(i);
}

// Computes exact Potree 128^3 spacing-grid LOD level for every point in sorted Morton order.
// Depth d uses top 3*(d+7) bits (bits 62 down to 42 - 3*d).
// If M[i] differs from M[i-1] at highest bit b:
//   b >= 42        -> first point in a new root 128^3 voxel -> level 0
//   b in [39..41]  -> first point in a new depth-1 128^3 voxel -> level 1
//   general: level = (62 - b) / 3 - 6   (clamped to [0, 14]; identical Morton -> 15)
__global__ void compute_voxel_lod_level_kernel(
    const uint64_t* __restrict__ sorted_morton,
    uint8_t* __restrict__ level_out,
    size_t n
) {
    size_t i = static_cast<size_t>(blockIdx.x) * blockDim.x + threadIdx.x;
    if (i >= n) return;
    if (i == 0) {
        level_out[0] = 0;
        return;
    }
    uint64_t diff = sorted_morton[i] ^ sorted_morton[i - 1];
    if (diff == 0ULL) {
        level_out[i] = 15;
        return;
    }
    int highest_bit = 63 - __clzll(static_cast<unsigned long long>(diff));
    if (highest_bit >= 42) {
        level_out[i] = 0;
        return;
    }
    int lvl = (62 - highest_bit) / 3 - 6;
    if (lvl < 0) lvl = 0;
    if (lvl > 14) lvl = 14;
    level_out[i] = static_cast<uint8_t>(lvl);
}

}  // namespace

bool query_best_cuda_device(CudaDeviceSummary& out) {
    int count = 0;
    if (cudaGetDeviceCount(&count) != cudaSuccess || count <= 0) {
        return false;
    }

    size_t best_free = 0;
    bool found = false;
    for (int id = 0; id < count; ++id) {
        if (cudaSetDevice(id) != cudaSuccess) continue;
        size_t free_b = 0, total_b = 0;
        if (cudaMemGetInfo(&free_b, &total_b) != cudaSuccess) continue;
        cudaDeviceProp prop{};
        if (cudaGetDeviceProperties(&prop, id) != cudaSuccess) continue;
        if (!found || free_b > best_free) {
            best_free = free_b;
            out.device_id = id;
            out.name = prop.name;
            out.major = prop.major;
            out.minor = prop.minor;
            out.free_vram_bytes = free_b;
            out.total_vram_bytes = total_b;
            found = true;
        }
    }
    return found;
}

size_t max_in_vram_points(size_t free_vram_bytes) {
    // Working set per point in VRAM:
    // d_xyz (12 B) + 2x uint64 morton (16 B) + 2x uint32 idx (8 B) + level (1 B) + CUB temp (~12 B) ~= 49 B/pt
    constexpr size_t kWorkingBytesPerPoint = 56;
    size_t usable = static_cast<size_t>(static_cast<double>(free_vram_bytes) * 0.65);
    return usable / kWorkingBytesPerPoint;
}

bool gpu_morton_sort_and_lod(
    int device_id,
    const std::vector<PointXYZ>& xyz,
    int32_t min_ix, int32_t min_iy, int32_t min_iz,
    double cube_span_int,
    std::vector<uint64_t>& out_morton,
    std::vector<uint32_t>& out_orig_idx,
    std::vector<uint8_t>& out_voxel_level,
    std::string& error_out
) {
    const size_t n = xyz.size();
    if (n == 0) {
        out_morton.clear();
        out_orig_idx.clear();
        out_voxel_level.clear();
        return true;
    }

    if (cudaError_t err = cudaSetDevice(device_id); err != cudaSuccess) {
        error_out = std::string("cudaSetDevice failed: ") + cudaGetErrorString(err);
        return false;
    }

    PointXYZ* d_xyz = nullptr;
    uint64_t* d_keys_in = nullptr;
    uint64_t* d_keys_out = nullptr;
    uint32_t* d_vals_in = nullptr;
    uint32_t* d_vals_out = nullptr;
    uint8_t* d_level = nullptr;
    void* d_temp = nullptr;
    size_t temp_bytes = 0;

    auto cleanup = [&]() {
        if (d_temp) cudaFree(d_temp);
        if (d_level) cudaFree(d_level);
        if (d_vals_out) cudaFree(d_vals_out);
        if (d_vals_in) cudaFree(d_vals_in);
        if (d_keys_out) cudaFree(d_keys_out);
        if (d_keys_in) cudaFree(d_keys_in);
        if (d_xyz) cudaFree(d_xyz);
    };

    auto fail = [&](const char* stage, cudaError_t err) -> bool {
        error_out = std::string(stage) + ": " + cudaGetErrorString(err);
        cleanup();
        return false;
    };

    cudaError_t err = cudaMalloc(&d_xyz, n * sizeof(PointXYZ));
    if (err != cudaSuccess) return fail("cudaMalloc d_xyz", err);
    err = cudaMalloc(&d_keys_in, n * sizeof(uint64_t));
    if (err != cudaSuccess) return fail("cudaMalloc d_keys_in", err);
    err = cudaMalloc(&d_vals_in, n * sizeof(uint32_t));
    if (err != cudaSuccess) return fail("cudaMalloc d_vals_in", err);

    err = cudaMemcpy(d_xyz, xyz.data(), n * sizeof(PointXYZ), cudaMemcpyHostToDevice);
    if (err != cudaSuccess) return fail("cudaMemcpy H2D xyz", err);

    const double inv_cube = 1.0 / (cube_span_int > 1.0 ? cube_span_int : 1.0);
    const int threads = 256;
    const int blocks = static_cast<int>((n + threads - 1) / threads);
    compute_morton63_potree_kernel<<<blocks, threads>>>(
        d_xyz, d_keys_in, d_vals_in, n,
        min_ix, min_iy, min_iz, inv_cube
    );
    err = cudaGetLastError();
    if (err != cudaSuccess) return fail("compute_morton63_potree_kernel", err);

    // Free d_xyz immediately before allocating sort output + CUB temp to minimize peak VRAM
    err = cudaDeviceSynchronize();
    if (err != cudaSuccess) return fail("sync after morton", err);
    cudaFree(d_xyz);
    d_xyz = nullptr;

    err = cudaMalloc(&d_keys_out, n * sizeof(uint64_t));
    if (err != cudaSuccess) return fail("cudaMalloc d_keys_out", err);
    err = cudaMalloc(&d_vals_out, n * sizeof(uint32_t));
    if (err != cudaSuccess) return fail("cudaMalloc d_vals_out", err);

    err = cub::DeviceRadixSort::SortPairs(
        nullptr, temp_bytes,
        d_keys_in, d_keys_out,
        d_vals_in, d_vals_out,
        static_cast<int>(n), 0, 63
    );
    if (err != cudaSuccess) return fail("CUB SortPairs query", err);

    err = cudaMalloc(&d_temp, temp_bytes);
    if (err != cudaSuccess) return fail("cudaMalloc d_temp", err);

    err = cub::DeviceRadixSort::SortPairs(
        d_temp, temp_bytes,
        d_keys_in, d_keys_out,
        d_vals_in, d_vals_out,
        static_cast<int>(n), 0, 63
    );
    if (err != cudaSuccess) return fail("CUB SortPairs exec", err);

    // Free sort inputs + temp before computing voxel LOD levels
    err = cudaDeviceSynchronize();
    if (err != cudaSuccess) return fail("sync after sort", err);
    cudaFree(d_temp); d_temp = nullptr;
    cudaFree(d_keys_in); d_keys_in = nullptr;
    cudaFree(d_vals_in); d_vals_in = nullptr;

    err = cudaMalloc(&d_level, n * sizeof(uint8_t));
    if (err != cudaSuccess) return fail("cudaMalloc d_level", err);

    compute_voxel_lod_level_kernel<<<blocks, threads>>>(d_keys_out, d_level, n);
    err = cudaGetLastError();
    if (err != cudaSuccess) return fail("compute_voxel_lod_level_kernel", err);

    out_morton.resize(n);
    out_orig_idx.resize(n);
    out_voxel_level.resize(n);

    err = cudaMemcpy(out_morton.data(), d_keys_out, n * sizeof(uint64_t), cudaMemcpyDeviceToHost);
    if (err != cudaSuccess) return fail("cudaMemcpy D2H morton", err);
    err = cudaMemcpy(out_orig_idx.data(), d_vals_out, n * sizeof(uint32_t), cudaMemcpyDeviceToHost);
    if (err != cudaSuccess) return fail("cudaMemcpy D2H orig_idx", err);
    err = cudaMemcpy(out_voxel_level.data(), d_level, n * sizeof(uint8_t), cudaMemcpyDeviceToHost);
    if (err != cudaSuccess) return fail("cudaMemcpy D2H voxel_level", err);

    cleanup();
    return true;
}

}  // namespace las2web
