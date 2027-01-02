#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace las2web {

constexpr int kFallbackExitCode = 42;

struct CudaDeviceSummary {
    int device_id = -1;
    std::string name;
    int major = 0;
    int minor = 0;
    size_t free_vram_bytes = 0;
    size_t total_vram_bytes = 0;
};

struct PointXYZ {
    int32_t x;
    int32_t y;
    int32_t z;
};

// Dynamically selects the NVIDIA GPU with the largest available VRAM (never hardcodes a card).
bool query_best_cuda_device(CudaDeviceSummary& out);

// Computes safe single-pass in-VRAM point budget (~65% of live free VRAM, ~56 B/point working set).
size_t max_in_vram_points(size_t free_vram_bytes);

// Runs full GPU preprocessing pipeline:
// 1. Uploads quantized XYZ (12 B/pt)
// 2. Computes 63-bit Potree 2.x Morton codes (X=bit2, Y=bit1, Z=bit0)
// 3. Globally sorts (morton_code, orig_index) via CUB DeviceRadixSort::SortPairs
// 4. Computes per-point minimum 128^3 voxel-LOD depth via single-pass __clzll kernel
// Outputs sorted morton codes, original point indices, and voxel LOD levels.
bool gpu_morton_sort_and_lod(
    int device_id,
    const std::vector<PointXYZ>& xyz,
    int32_t min_ix, int32_t min_iy, int32_t min_iz,
    double cube_span_int,
    std::vector<uint64_t>& out_morton,
    std::vector<uint32_t>& out_orig_idx,
    std::vector<uint8_t>& out_voxel_level,
    std::string& error_out
);

// Bit-exact multi-threaded CPU equivalent of gpu_morton_sort_and_lod (for CPU-only systems / --cpu-only).
bool cpu_morton_sort_and_lod(
    const std::vector<PointXYZ>& xyz,
    int32_t min_ix, int32_t min_iy, int32_t min_iz,
    double cube_span_int,
    unsigned num_threads,
    std::vector<uint64_t>& out_morton,
    std::vector<uint32_t>& out_orig_idx,
    std::vector<uint8_t>& out_voxel_level
);

}  // namespace las2web
