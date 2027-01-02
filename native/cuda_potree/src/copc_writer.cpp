#include "copc_writer.hpp"

#include <lazperf/lazperf.hpp>
#include <lazperf/vlr.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <queue>
#include <thread>
#include <vector>

namespace las2web {

namespace {

constexpr size_t kCopcBatchPoints = 1500000;  // ~54 MB raw + ~15 MB compressed per batch

#pragma pack(push, 1)
struct Las14PublicHeader {
    char signature[4];
    uint16_t file_source_id;
    uint16_t global_encoding;
    uint8_t project_id[16];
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
    uint64_t start_of_waveform;
    uint64_t start_of_first_evlr;
    uint32_t num_evlrs;
    uint64_t extended_num_points;
    uint64_t extended_points_by_return[15];
};
static_assert(sizeof(Las14PublicHeader) == 375, "LAS 1.4 header must be 375 bytes");

struct CopcHierarchyEntry {
    int32_t level;
    int32_t x;
    int32_t y;
    int32_t z;
    int64_t offset;
    int32_t byte_size;
    int32_t point_count;
};
static_assert(sizeof(CopcHierarchyEntry) == 32, "COPC hierarchy entry must be 32 bytes");
#pragma pack(pop)

struct NodeChunkMeta {
    int64_t file_offset = 0;
    int32_t byte_size = 0;
    int32_t point_count = 0;
};

struct CopcHierPage {
    int32_t root_node_idx = 0;
    uint64_t file_offset = 0;
    uint64_t byte_size = 0;
    struct PendingEntry {
        CopcHierarchyEntry entry{};
        int32_t child_page_idx = -1;
    };
    std::vector<PendingEntry> entries;
};

uint8_t choose_target_las14_format(uint8_t src_fmt) {
    if (src_fmt == 8) return 8;
    if (src_fmt == 2 || src_fmt == 3 || src_fmt == 7) return 7;
    return 6;
}

void copy_fixed_str(char* dst, size_t cap, const char* src, bool ensure_null_term = false) {
    std::memset(dst, 0, cap);
    if (!src || cap == 0) return;
    const size_t max_copy = ensure_null_term ? (cap - 1) : cap;
    const size_t len = std::min(std::strlen(src), max_copy);
    if (len > 0) std::memcpy(dst, src, len);
}

void write_str_padded(char* dst, size_t cap, const char* src) {
    copy_fixed_str(dst, cap, src, true);
}

void convert_record_to_las14(
    uint8_t target_fmt,
    uint8_t src_fmt,
    const uint8_t* src,
    uint16_t src_len,
    double src_sx, double src_sy, double src_sz,
    double src_ox, double src_oy, double src_oz,
    double center_x, double center_y, double center_z,
    double inv_out_scale,
    uint8_t* dst,
    int32_t& out_qx, int32_t& out_qy, int32_t& out_qz,
    uint8_t& out_ret_num,
    double& out_gps,
    bool& out_has_gps
) {
    const uint16_t out_len = base_record_length(target_fmt);
    std::memset(dst, 0, out_len);

    int32_t rx = 0, ry = 0, rz = 0;
    std::memcpy(&rx, src + 0, 4);
    std::memcpy(&ry, src + 4, 4);
    std::memcpy(&rz, src + 8, 4);
    const double wx = rx * src_sx + src_ox;
    const double wy = ry * src_sy + src_oy;
    const double wz = rz * src_sz + src_oz;

    out_qx = static_cast<int32_t>(std::llround((wx - center_x) * inv_out_scale));
    out_qy = static_cast<int32_t>(std::llround((wy - center_y) * inv_out_scale));
    out_qz = static_cast<int32_t>(std::llround((wz - center_z) * inv_out_scale));
    std::memcpy(dst + 0, &out_qx, 4);
    std::memcpy(dst + 4, &out_qy, 4);
    std::memcpy(dst + 8, &out_qz, 4);

    // Intensity (offset 12 in all supported formats)
    std::memcpy(dst + 12, src + 12, 2);

    out_has_gps = false;
    out_gps = 0.0;

    if (format_is_extended(src_fmt)) {
        // Source is already LAS 1.4 Format 6/7/8
        const uint8_t b14 = src[14];
        out_ret_num = b14 & 0x0Fu;
        dst[14] = b14;
        dst[15] = src[15];
        dst[16] = src[16];
        dst[17] = src[17];
        std::memcpy(dst + 18, src + 18, 2);  // scan angle int16
        std::memcpy(dst + 20, src + 20, 2);  // point source id
        if (src_len >= 30) {
            std::memcpy(&out_gps, src + 22, 8);
            if (!std::isfinite(out_gps)) out_gps = 0.0;
            std::memcpy(dst + 22, &out_gps, 8);
            out_has_gps = true;
        }
        if (target_fmt >= 7 && src_fmt >= 7 && src_len >= 36) {
            std::memcpy(dst + 30, src + 30, 6);  // RGB
        }
        if (target_fmt == 8 && src_fmt == 8 && src_len >= 38) {
            std::memcpy(dst + 36, src + 36, 2);  // NIR
        }
    } else {
        // Upgrade LAS 1.2/1.3 Format 0/1/2/3 -> LAS 1.4 Format 6/7
        const uint8_t b14 = src[14];
        const uint8_t ret_num = b14 & 0x07u;
        const uint8_t num_ret = (b14 >> 3) & 0x07u;
        const uint8_t scan_dir = (b14 >> 6) & 0x01u;
        const uint8_t eof = (b14 >> 7) & 0x01u;
        out_ret_num = ret_num;
        dst[14] = static_cast<uint8_t>((ret_num & 0x0Fu) | ((num_ret & 0x0Fu) << 4));

        const uint8_t b15 = src[15];
        const uint8_t cls = b15 & 0x1Fu;
        const uint8_t synthetic = (b15 >> 5) & 0x01u;
        const uint8_t keypoint = (b15 >> 6) & 0x01u;
        const uint8_t withheld = (b15 >> 7) & 0x01u;
        const uint8_t flags14 = static_cast<uint8_t>(synthetic | (keypoint << 1) | (withheld << 2));
        dst[15] = static_cast<uint8_t>(flags14 | (scan_dir << 6) | (eof << 7));
        dst[16] = cls;

        const int8_t scan_angle_rank = static_cast<int8_t>(src[16]);
        long long sa_raw = std::llround(static_cast<double>(scan_angle_rank) / 0.006);
        if (sa_raw < -30000) sa_raw = -30000;
        if (sa_raw > 30000) sa_raw = 30000;
        const int16_t scan_angle = static_cast<int16_t>(sa_raw);
        dst[17] = src[17];  // user_data
        std::memcpy(dst + 18, &scan_angle, 2);
        std::memcpy(dst + 20, src + 18, 2);  // point_source_id

        const int gps_off = gps_offset_for_format(src_fmt);
        if (gps_off >= 0 && gps_off + 8 <= src_len) {
            std::memcpy(&out_gps, src + gps_off, 8);
            if (!std::isfinite(out_gps)) out_gps = 0.0;
            std::memcpy(dst + 22, &out_gps, 8);
            out_has_gps = true;
        }
        if (target_fmt >= 7) {
            const int rgb_off = rgb_offset_for_format(src_fmt);
            if (rgb_off >= 0 && rgb_off + 6 <= src_len) {
                std::memcpy(dst + 30, src + rgb_off, 6);
            }
        }
    }
}

void build_copc_page_recursive(
    const std::vector<OctreeNode>& nodes,
    const std::vector<NodeChunkMeta>& chunk_meta,
    std::vector<CopcHierPage>& pages,
    int32_t page_idx,
    bool paged
) {
    const int32_t page_root = pages[page_idx].root_node_idx;
    const int root_depth = nodes[page_root].depth;

    std::queue<int32_t> q;
    q.push(page_root);

    std::vector<std::pair<size_t, int32_t>> child_page_links;

    while (!q.empty()) {
        const int32_t u = q.front();
        q.pop();
        const OctreeNode& node = nodes[u];
        const int rel_depth = node.depth - root_depth;

        if (paged && rel_depth == kStepSize && node.child_mask != 0) {
            CopcHierPage::PendingEntry pe{};
            pe.entry.level = node.depth;
            pe.entry.x = node.vx;
            pe.entry.y = node.vy;
            pe.entry.z = node.vz;
            pe.entry.offset = 0;
            pe.entry.byte_size = 0;
            pe.entry.point_count = -1;  // sentinel: pointer to child hierarchy page
            child_page_links.push_back({pages[page_idx].entries.size(), u});
            pages[page_idx].entries.push_back(pe);
        } else {
            const NodeChunkMeta& cm = chunk_meta[u];
            CopcHierPage::PendingEntry pe{};
            pe.entry.level = node.depth;
            pe.entry.x = node.vx;
            pe.entry.y = node.vy;
            pe.entry.z = node.vz;
            pe.entry.offset = (cm.point_count > 0) ? cm.file_offset : 0;
            pe.entry.byte_size = (cm.point_count > 0) ? cm.byte_size : 0;
            pe.entry.point_count = cm.point_count;
            pages[page_idx].entries.push_back(pe);

            for (int oct = 0; oct < 8; ++oct) {
                if (node.child_mask & (1u << oct)) {
                    q.push(node.children[oct]);
                }
            }
        }
    }

    for (const auto& [entry_pos, child_root_node] : child_page_links) {
        const int32_t child_page_idx = static_cast<int32_t>(pages.size());
        pages.emplace_back();
        pages[child_page_idx].root_node_idx = child_root_node;
        build_copc_page_recursive(nodes, chunk_meta, pages, child_page_idx, paged);
        pages[page_idx].entries[entry_pos].child_page_idx = child_page_idx;
    }

    std::sort(
        pages[page_idx].entries.begin(),
        pages[page_idx].entries.end(),
        [](const CopcHierPage::PendingEntry& a, const CopcHierPage::PendingEntry& b) {
            if (a.entry.level != b.entry.level) return a.entry.level < b.entry.level;
            if (a.entry.x != b.entry.x) return a.entry.x < b.entry.x;
            if (a.entry.y != b.entry.y) return a.entry.y < b.entry.y;
            return a.entry.z < b.entry.z;
        }
    );
}

void write_vlr_header(std::ostream& os, const char* user_id, uint16_t record_id, uint16_t data_len, const char* desc) {
    uint16_t reserved = 0;
    char uid[16]{};
    char dsc[32]{};
    copy_fixed_str(uid, sizeof(uid), user_id);
    copy_fixed_str(dsc, sizeof(dsc), desc);
    os.write(reinterpret_cast<const char*>(&reserved), 2);
    os.write(uid, 16);
    os.write(reinterpret_cast<const char*>(&record_id), 2);
    os.write(reinterpret_cast<const char*>(&data_len), 2);
    os.write(dsc, 32);
}

}  // namespace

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
    double out_scale_in,
    unsigned num_threads
) {
    (void)xyz;
    CopcWriteResult res{};
    const uint8_t target_fmt = choose_target_las14_format(common_src_fmt);
    res.target_format = target_fmt;
    const uint16_t rec_len = base_record_length(target_fmt);

    // COPC root cube centered at (center_x, center_y, center_z) with radius halfsize
    const double halfsize = std::max(cube_size * 0.5, 1e-6);
    const double center_x = g_min_x + halfsize;
    const double center_y = g_min_y + halfsize;
    const double center_z = g_min_z + halfsize;
    double out_scale = (out_scale_in > 0.0 && std::isfinite(out_scale_in)) ? out_scale_in : 0.001;
    if (halfsize / out_scale > 1.9e9) {
        out_scale = halfsize / 1.9e9;
    }
    const double inv_out_scale = 1.0 / out_scale;
    const double spacing = cube_size / 128.0;

    // Optional WKT CRS VLR (record_id 2112) preserved from first input file that has one
    const std::vector<uint8_t>* wkt_vlr = nullptr;
    for (const auto& m : metas) {
        if (!m.wkt_crs_vlr.empty() && m.wkt_crs_vlr.size() <= 65535) {
            wkt_vlr = &m.wkt_crs_vlr;
            break;
        }
    }

    // Build LAZ variable-chunk VLR via laz-perf 3.4.0
    lazperf::laz_vlr laz_vlr_obj(target_fmt, 0, lazperf::VariableChunkSize);
    const std::vector<char> laz_vlr_bytes = laz_vlr_obj.data();
    if (laz_vlr_bytes.size() > 65535) {
        res.error = "laz_vlr exceeds maximum VLR length.";
        return res;
    }

    const uint32_t num_vlrs = 2u + (wkt_vlr ? 1u : 0u);
    const uint32_t vlr_total_bytes =
        static_cast<uint32_t>(54 + 160) +
        static_cast<uint32_t>(54 + laz_vlr_bytes.size()) +
        (wkt_vlr ? static_cast<uint32_t>(54 + wkt_vlr->size()) : 0u);
    const uint32_t offset_to_point_data = 375u + vlr_total_bytes;

    // Ensure parent directory exists
    if (output_path.has_parent_path()) {
        fs::create_directories(output_path.parent_path());
    }

    std::fstream ofs(output_path, std::ios::binary | std::ios::in | std::ios::out | std::ios::trunc);
    if (!ofs) {
        res.error = "Failed to open COPC output file for writing: " + output_path.string();
        return res;
    }

    // Prepare LAS 1.4 header placeholder
    Las14PublicHeader hdr{};
    std::memcpy(hdr.signature, "LASF", 4);
    hdr.global_encoding = metas.empty() ? 0 : (metas[0].global_encoding & 0x0001u);  // preserve GPS time type bit
    if (wkt_vlr) hdr.global_encoding |= 0x0010u;  // WKT CRS bit
    hdr.version_major = 1;
    hdr.version_minor = 4;
    write_str_padded(hdr.system_identifier, sizeof(hdr.system_identifier), "LAS2WEB");
    write_str_padded(hdr.generating_software, sizeof(hdr.generating_software), "Las2Web CUDA/COPC Engine");
    {
        const std::time_t now = std::time(nullptr);
        std::tm utc{};
#ifdef _WIN32
        gmtime_s(&utc, &now);
#else
        gmtime_r(&now, &utc);
#endif
        hdr.creation_day = static_cast<uint16_t>(utc.tm_yday + 1);
        hdr.creation_year = static_cast<uint16_t>(utc.tm_year + 1900);
    }
    hdr.header_size = 375;
    hdr.offset_to_point_data = offset_to_point_data;
    hdr.num_vlrs = num_vlrs;
    hdr.point_data_format = static_cast<uint8_t>(target_fmt | 0x80u);
    hdr.point_data_record_length = rec_len;
    hdr.legacy_num_points = 0;  // MUST be 0 for LAS 1.4 PDRF >= 6
    hdr.x_scale = out_scale; hdr.y_scale = out_scale; hdr.z_scale = out_scale;
    hdr.x_offset = center_x; hdr.y_offset = center_y; hdr.z_offset = center_z;
    hdr.extended_num_points = total_points;

    // Write header placeholder
    ofs.write(reinterpret_cast<const char*>(&hdr), sizeof(hdr));

    // VLR #0 (MUST be first VLR): COPC Info VLR (160 bytes)
    const std::streamoff copc_vlr_payload_pos = ofs.tellp() + static_cast<std::streamoff>(54);
    write_vlr_header(ofs, "copc", 1, 160, "COPC info VLR");
    lazperf::copc_info_vlr copc_info{};
    copc_info.center_x = center_x;
    copc_info.center_y = center_y;
    copc_info.center_z = center_z;
    copc_info.halfsize = halfsize;
    copc_info.spacing = spacing;
    copc_info.root_hier_offset = 0;
    copc_info.root_hier_size = 0;
    copc_info.gpstime_minimum = 0.0;
    copc_info.gpstime_maximum = 0.0;
    copc_info.write(ofs);

    // VLR #1: laszip encoded VLR (record_id 22204)
    write_vlr_header(ofs, "laszip encoded", 22204, static_cast<uint16_t>(laz_vlr_bytes.size()), "lazperf variant");
    ofs.write(laz_vlr_bytes.data(), static_cast<std::streamsize>(laz_vlr_bytes.size()));

    // VLR #2 (optional): WKT CRS VLR (record_id 2112)
    if (wkt_vlr) {
        write_vlr_header(ofs, "LASF_Projection", 2112, static_cast<uint16_t>(wkt_vlr->size()), "WKT CRS");
        ofs.write(reinterpret_cast<const char*>(wkt_vlr->data()), static_cast<std::streamsize>(wkt_vlr->size()));
    }

    // Reserve 8-byte chunk table offset at offset_to_point_data
    const int64_t dummy_ct_off = 0;
    ofs.write(reinterpret_cast<const char*>(&dummy_ct_off), sizeof(dummy_ct_off));

    // Compress & stream all non-empty octree nodes in parallel batches
    const bool single_file = (metas.size() == 1);
    std::vector<NodeChunkMeta> chunk_meta(nodes.size());
    std::vector<lazperf::chunk> laz_chunks;
    laz_chunks.reserve(bfs_order.size());

    int32_t g_min_qx = std::numeric_limits<int32_t>::max();
    int32_t g_min_qy = std::numeric_limits<int32_t>::max();
    int32_t g_min_qz = std::numeric_limits<int32_t>::max();
    int32_t g_max_qx = std::numeric_limits<int32_t>::lowest();
    int32_t g_max_qy = std::numeric_limits<int32_t>::lowest();
    int32_t g_max_qz = std::numeric_limits<int32_t>::lowest();
    double gps_min = std::numeric_limits<double>::max();
    double gps_max = std::numeric_limits<double>::lowest();
    bool gps_seen = false;
    std::array<uint64_t, 15> ext_by_return{};

    uint64_t points_written = 0;
    int last_reported_pct = 0;
    std::cout << "COPC COMPRESSING 0% (target LAS 1.4 Format " << static_cast<int>(target_fmt)
              << ", " << num_threads << " threads)\n";

    std::vector<int32_t> batch_nodes;
    size_t batch_pts = 0;

    auto flush_copc_batch = [&]() -> bool {
        if (batch_nodes.empty()) return true;
        const size_t bn = batch_nodes.size();
        std::vector<std::vector<uint8_t>> comp_bufs(bn);
        const unsigned nt = std::max(1u, std::min<unsigned>(num_threads, static_cast<unsigned>(bn)));

        struct ThreadStats {
            int32_t min_qx = std::numeric_limits<int32_t>::max();
            int32_t min_qy = std::numeric_limits<int32_t>::max();
            int32_t min_qz = std::numeric_limits<int32_t>::max();
            int32_t max_qx = std::numeric_limits<int32_t>::lowest();
            int32_t max_qy = std::numeric_limits<int32_t>::lowest();
            int32_t max_qz = std::numeric_limits<int32_t>::lowest();
            double gps_min = std::numeric_limits<double>::max();
            double gps_max = std::numeric_limits<double>::lowest();
            bool gps_seen = false;
            std::array<uint64_t, 15> ret{};
            bool ok = true;
            std::string err;
        };
        std::vector<ThreadStats> tstats(nt);
        std::vector<std::thread> workers;
        workers.reserve(nt);

        for (unsigned ti = 0; ti < nt; ++ti) {
            workers.emplace_back([&, ti]() {
                try {
                    auto& ts = tstats[ti];
                    std::vector<uint8_t> raw_pt(rec_len);
                    for (size_t bi = ti; bi < bn; bi += nt) {
                        const int32_t u = batch_nodes[bi];
                        const OctreeNode& node = nodes[u];
                        auto& out_buf = comp_bufs[bi];
                        out_buf.reserve(node.point_indices.size() * 10);

                        lazperf::OutputCb cb = [&out_buf](const unsigned char* data, size_t len) {
                            out_buf.insert(out_buf.end(), data, data + len);
                        };
                        auto comp = lazperf::build_las_compressor(cb, target_fmt, 0);
                        if (!comp) {
                            ts.ok = false;
                            ts.err = "Failed to build LAZ compressor.";
                            return;
                        }

                        for (uint32_t gidx : node.point_indices) {
                            const size_t fi = single_file ? 0 : find_file_idx(metas, gidx);
                            const auto& mf = metas[fi];
                            const uint8_t* src_rec = mf.raw_records.data() +
                                static_cast<size_t>(gidx - mf.global_point_offset) * mf.record_length;

                            int32_t qx = 0, qy = 0, qz = 0;
                            uint8_t ret_num = 0;
                            double gps = 0.0;
                            bool has_gps = false;
                            convert_record_to_las14(
                                target_fmt, mf.point_format, src_rec, mf.record_length,
                                mf.sx, mf.sy, mf.sz, mf.ox, mf.oy, mf.oz,
                                center_x, center_y, center_z, inv_out_scale,
                                raw_pt.data(), qx, qy, qz, ret_num, gps, has_gps
                            );
                            if (qx < ts.min_qx) ts.min_qx = qx;
                            if (qy < ts.min_qy) ts.min_qy = qy;
                            if (qz < ts.min_qz) ts.min_qz = qz;
                            if (qx > ts.max_qx) ts.max_qx = qx;
                            if (qy > ts.max_qy) ts.max_qy = qy;
                            if (qz > ts.max_qz) ts.max_qz = qz;
                            if (ret_num >= 1 && ret_num <= 15) ts.ret[ret_num - 1]++;
                            if (has_gps) {
                                if (!ts.gps_seen) {
                                    ts.gps_min = ts.gps_max = gps;
                                    ts.gps_seen = true;
                                } else {
                                    if (gps < ts.gps_min) ts.gps_min = gps;
                                    if (gps > ts.gps_max) ts.gps_max = gps;
                                }
                            }
                            comp->compress(reinterpret_cast<const char*>(raw_pt.data()));
                        }
                        comp->done();
                    }
                } catch (const std::exception& e) {
                    tstats[ti].ok = false;
                    tstats[ti].err = std::string("COPC LAZ compression error: ") + e.what();
                }
            });
        }
        for (auto& w : workers) w.join();

        for (unsigned ti = 0; ti < nt; ++ti) {
            const auto& ts = tstats[ti];
            if (!ts.ok) {
                res.error = ts.err;
                return false;
            }
            if (ts.min_qx < g_min_qx) g_min_qx = ts.min_qx;
            if (ts.min_qy < g_min_qy) g_min_qy = ts.min_qy;
            if (ts.min_qz < g_min_qz) g_min_qz = ts.min_qz;
            if (ts.max_qx > g_max_qx) g_max_qx = ts.max_qx;
            if (ts.max_qy > g_max_qy) g_max_qy = ts.max_qy;
            if (ts.max_qz > g_max_qz) g_max_qz = ts.max_qz;
            if (ts.gps_seen) {
                if (!gps_seen) {
                    gps_min = ts.gps_min;
                    gps_max = ts.gps_max;
                    gps_seen = true;
                } else {
                    if (ts.gps_min < gps_min) gps_min = ts.gps_min;
                    if (ts.gps_max > gps_max) gps_max = ts.gps_max;
                }
            }
            for (size_t r = 0; r < 15; ++r) ext_by_return[r] += ts.ret[r];
        }

        for (size_t bi = 0; bi < bn; ++bi) {
            const int32_t u = batch_nodes[bi];
            const auto& buf = comp_bufs[bi];
            const uint32_t pt_cnt = static_cast<uint32_t>(nodes[u].point_indices.size());
            const int64_t chunk_pos = static_cast<int64_t>(ofs.tellp());
            ofs.write(reinterpret_cast<const char*>(buf.data()), static_cast<std::streamsize>(buf.size()));
            chunk_meta[u].file_offset = chunk_pos;
            chunk_meta[u].byte_size = static_cast<int32_t>(buf.size());
            chunk_meta[u].point_count = static_cast<int32_t>(pt_cnt);
            laz_chunks.push_back({static_cast<uint64_t>(pt_cnt), static_cast<uint64_t>(buf.size())});
            points_written += pt_cnt;
        }

        const int pct = (total_points > 0) ? static_cast<int>(points_written * 100 / total_points) : 100;
        if (pct >= last_reported_pct + 15 || pct == 100) {
            last_reported_pct = pct;
            std::cout << "COPC COMPRESSING " << pct << "%\n";
        }

        batch_nodes.clear();
        batch_pts = 0;
        return static_cast<bool>(ofs);
    };

    for (int32_t u : bfs_order) {
        const size_t cnt = nodes[u].point_indices.size();
        if (cnt == 0) continue;
        if (!batch_nodes.empty() && batch_pts + cnt > kCopcBatchPoints) {
            if (!flush_copc_batch()) {
                if (res.error.empty()) res.error = "Write error while streaming COPC chunks.";
                return res;
            }
        }
        batch_nodes.push_back(u);
        batch_pts += cnt;
    }
    if (!flush_copc_batch()) {
        if (res.error.empty()) res.error = "Write error while flushing final COPC chunk batch.";
        return res;
    }

    // Write LAZ variable chunk table
    std::cout << "COPC WRITING 50%\n";
    const int64_t chunk_table_offset = static_cast<int64_t>(ofs.tellp());
    {
        const uint32_t ct_version = 0;
        const uint32_t ct_count = static_cast<uint32_t>(laz_chunks.size());
        ofs.write(reinterpret_cast<const char*>(&ct_version), sizeof(ct_version));
        ofs.write(reinterpret_cast<const char*>(&ct_count), sizeof(ct_count));
        std::vector<uint8_t> ct_bytes;
        lazperf::OutputCb ct_cb = [&ct_bytes](const unsigned char* data, size_t len) {
            ct_bytes.insert(ct_bytes.end(), data, data + len);
        };
        lazperf::compress_chunk_table(ct_cb, laz_chunks, true);
        ofs.write(reinterpret_cast<const char*>(ct_bytes.data()), static_cast<std::streamsize>(ct_bytes.size()));
    }

    // Build COPC hierarchy pages (single page if <= 256 nodes, else stepSize=4 paged tree)
    const bool use_paging = (nodes.size() > 256);
    std::vector<CopcHierPage> pages;
    pages.emplace_back();
    pages[0].root_node_idx = 0;
    build_copc_page_recursive(nodes, chunk_meta, pages, 0, use_paging);

    const uint64_t evlr_start = static_cast<uint64_t>(ofs.tellp());
    const uint64_t hier_payload_start = evlr_start + 60ULL;
    uint64_t cur_page_off = hier_payload_start;
    uint64_t total_hier_bytes = 0;
    for (auto& pg : pages) {
        pg.file_offset = cur_page_off;
        pg.byte_size = static_cast<uint64_t>(pg.entries.size()) * sizeof(CopcHierarchyEntry);
        cur_page_off += pg.byte_size;
        total_hier_bytes += pg.byte_size;
    }

    // Write EVLR #0 header (60 bytes)
    {
        uint16_t reserved = 0;
        char uid[16]{};
        char desc[32]{};
        copy_fixed_str(uid, sizeof(uid), "copc");
        copy_fixed_str(desc, sizeof(desc), "EPT Hierarchy");
        const uint16_t record_id = 1000;
        ofs.write(reinterpret_cast<const char*>(&reserved), 2);
        ofs.write(uid, 16);
        ofs.write(reinterpret_cast<const char*>(&record_id), 2);
        ofs.write(reinterpret_cast<const char*>(&total_hier_bytes), 8);
        ofs.write(desc, 32);
    }

    // Write hierarchy pages payload
    for (const auto& pg : pages) {
        for (const auto& pe : pg.entries) {
            CopcHierarchyEntry e = pe.entry;
            if (pe.child_page_idx >= 0) {
                const auto& child_pg = pages[static_cast<size_t>(pe.child_page_idx)];
                e.offset = static_cast<int64_t>(child_pg.file_offset);
                e.byte_size = static_cast<int32_t>(child_pg.byte_size);
                e.point_count = -1;
            }
            ofs.write(reinterpret_cast<const char*>(&e), sizeof(e));
        }
    }

    const uint64_t final_file_size = static_cast<uint64_t>(ofs.tellp());

    // Patch 8-byte chunk_table_offset at offset_to_point_data
    ofs.seekp(static_cast<std::streamoff>(offset_to_point_data), std::ios::beg);
    ofs.write(reinterpret_cast<const char*>(&chunk_table_offset), sizeof(chunk_table_offset));

    // Patch LAS 1.4 header (exact quantized bounds, EVLR pointer, extended return counts)
    if (total_points > 0) {
        hdr.min_x = g_min_qx * out_scale + center_x;
        hdr.max_x = g_max_qx * out_scale + center_x;
        hdr.min_y = g_min_qy * out_scale + center_y;
        hdr.max_y = g_max_qy * out_scale + center_y;
        hdr.min_z = g_min_qz * out_scale + center_z;
        hdr.max_z = g_max_qz * out_scale + center_z;
    }
    hdr.start_of_first_evlr = evlr_start;
    hdr.num_evlrs = 1;
    for (size_t r = 0; r < 15; ++r) {
        hdr.extended_points_by_return[r] = ext_by_return[r];
    }
    ofs.seekp(0, std::ios::beg);
    ofs.write(reinterpret_cast<const char*>(&hdr), sizeof(hdr));

    // Patch COPC Info VLR #0 (root_hier_offset points to EVLR PAYLOAD, not header!)
    copc_info.root_hier_offset = pages[0].file_offset;
    copc_info.root_hier_size = pages[0].byte_size;
    copc_info.gpstime_minimum = gps_seen ? finite_or_zero(gps_min) : 0.0;
    copc_info.gpstime_maximum = gps_seen ? finite_or_zero(gps_max) : 0.0;
    ofs.seekp(copc_vlr_payload_pos, std::ios::beg);
    copc_info.write(ofs);

    ofs.flush();
    if (!ofs) {
        res.error = "Write/flush error while finalizing COPC file.";
        return res;
    }
    ofs.close();

    res.ok = true;
    res.file_size_bytes = final_file_size;
    res.chunk_count = static_cast<uint64_t>(laz_chunks.size());
    res.page_count = static_cast<uint64_t>(pages.size());
    std::cout << "COPC WRITING 100% (chunks=" << res.chunk_count
              << ", pages=" << res.page_count
              << ", size=" << std::fixed << std::setprecision(2)
              << (static_cast<double>(res.file_size_bytes) / (1024.0 * 1024.0)) << " MiB)\n";
    return res;
}

}  // namespace las2web
