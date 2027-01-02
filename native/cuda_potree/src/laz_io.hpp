#pragma once

#include "las_types.hpp"

#include <filesystem>
#include <string>

namespace las2web {

// Reads LAS/LAZ/COPC header (1.2-1.4) and extracts LAZ + WKT CRS VLRs.
bool read_las_meta(const std::filesystem::path& p, LasFileMeta& out, std::string& err);

// Reads & decompresses a LAZ (or COPC) file into m.raw_records in parallel (or sequential stream
// followed by parallel decompression on cloud/virtual drives), returning global XYZ bounds.
bool read_and_decode_laz_file(
    LasFileMeta& m,
    unsigned num_threads,
    bool cloud_or_virtual,
    double& out_min_x, double& out_min_y, double& out_min_z,
    double& out_max_x, double& out_max_y, double& out_max_z,
    std::string& err
);

}  // namespace las2web
