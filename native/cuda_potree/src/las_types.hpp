#pragma once

#include <array>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace las2web {

namespace fs = std::filesystem;

constexpr int kStepSize = 4;

#pragma pack(push, 1)
struct LasPublicHeaderPrefix {
    char signature[4];
    uint16_t file_source_id;
    uint16_t global_encoding;
    uint32_t project_id_1;
    uint16_t project_id_2;
    uint16_t project_id_3;
    uint8_t project_id_4[8];
    uint8_t version_major;
    uint8_t version_minor;
    char system_identifier[32];
    char generating_software[32];
    uint16_t creation_day;
    uint16_t creation_year;
    uint16_t header_size;
    uint32_t offset_to_point_data;
    uint32_t num_vlrs;
    uint8_t point_data_format;
    uint16_t point_data_record_length;
    uint32_t legacy_num_points;
    uint32_t legacy_points_by_return[5];
    double x_scale, y_scale, z_scale;
    double x_offset, y_offset, z_offset;
    double max_x, min_x, max_y, min_y, max_z, min_z;
};
#pragma pack(pop)

struct LasFileMeta {
    fs::path path;
    uint64_t point_count = 0;
    uint64_t global_point_offset = 0;
    uint32_t offset_to_data = 0;
    uint16_t header_size = 0;
    uint16_t global_encoding = 0;
    uint32_t num_vlrs = 0;
    uint8_t version_major = 1;
    uint8_t version_minor = 2;
    uint8_t point_format = 0;
    uint16_t record_length = 0;
    bool is_laz = false;
    double sx = 0.001, sy = 0.001, sz = 0.001;
    double ox = 0.0, oy = 0.0, oz = 0.0;
    double min_x = 0.0, min_y = 0.0, min_z = 0.0;
    double max_x = 0.0, max_y = 0.0, max_z = 0.0;
    std::vector<uint8_t> laz_vlr_data;   // user_id="laszip encoded", record_id=22204
    std::vector<uint8_t> wkt_crs_vlr;    // user_id="LASF_Projection", record_id=2112
    std::vector<uint8_t> raw_records;
};

struct OctreeNode {
    int depth = 0;
    int32_t vx = 0;
    int32_t vy = 0;
    int32_t vz = 0;
    uint8_t child_mask = 0;
    std::array<int32_t, 8> children = {-1, -1, -1, -1, -1, -1, -1, -1};
    std::vector<uint32_t> point_indices;
    uint64_t octree_byte_offset = 0;
    uint64_t octree_byte_size = 0;
};

inline bool is_supported_format(uint8_t fmt) {
    return fmt == 0 || fmt == 1 || fmt == 2 || fmt == 3 || fmt == 6 || fmt == 7 || fmt == 8;
}

inline bool format_has_gps(uint8_t fmt) {
    return fmt == 1 || fmt == 3 || fmt == 6 || fmt == 7 || fmt == 8;
}

inline bool format_has_rgb(uint8_t fmt) {
    return fmt == 2 || fmt == 3 || fmt == 7 || fmt == 8;
}

inline bool format_is_extended(uint8_t fmt) {
    return fmt >= 6;
}

inline uint16_t base_record_length(uint8_t fmt) {
    switch (fmt) {
        case 0: return 20;
        case 1: return 28;
        case 2: return 26;
        case 3: return 34;
        case 6: return 30;
        case 7: return 36;
        case 8: return 38;
        default: return 0;
    }
}

inline int rgb_offset_for_format(uint8_t fmt) {
    switch (fmt) {
        case 2: return 20;
        case 3: return 28;
        case 7: return 30;
        case 8: return 30;
        default: return -1;
    }
}

inline int gps_offset_for_format(uint8_t fmt) {
    switch (fmt) {
        case 1: return 20;
        case 3: return 20;
        case 6: return 22;
        case 7: return 22;
        case 8: return 22;
        default: return -1;
    }
}

inline double finite_or_zero(double v) {
    return std::isfinite(v) ? v : 0.0;
}

inline size_t find_file_idx(const std::vector<LasFileMeta>& metas, uint64_t global_idx) {
    size_t lo = 0, hi = metas.size();
    while (lo + 1 < hi) {
        size_t mid = (lo + hi) >> 1;
        if (metas[mid].global_point_offset <= global_idx) lo = mid;
        else hi = mid;
    }
    return lo;
}

bool is_virtual_or_cloud_path(const fs::path& p);

}  // namespace las2web
