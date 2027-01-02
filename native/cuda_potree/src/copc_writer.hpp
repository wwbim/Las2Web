#pragma once

#include "gpu_octree.cuh"
#include "las_types.hpp"

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace las2web {

struct CopcWriteResult {
    bool ok = false;
    uint8_t target_format = 6;
    uint64_t file_size_bytes = 0;
    uint64_t chunk_count = 0;
    uint64_t page_count = 0;
    std::string error;
};

// Writes a spec-compliant COPC 1.0 (.copc.laz) file from the pre-built octree.
// Compresses node chunks in parallel batches and streams directly to disk to keep peak RAM low.
CopcWriteResult write_copc_file(
    const fs::path& output_path,
    const std::vector<LasFileMeta>& metas,
    uint8_t common_src_fmt,
    const std::vector<PointXYZ>& xyz,
    const std::vector<OctreeNode>& nodes,
    const std::vector<int32_t>& bfs_order,
    uint64_t total_points,
    double g_min_x, double g_min_y, double g_min_z,
    double cube_size,
    double out_scale,
    unsigned num_threads
);

}  // namespace las2web
