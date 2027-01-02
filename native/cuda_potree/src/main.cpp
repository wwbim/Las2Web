// Las2Web Native C++20 + CUDA 13 Dual-Format Converter Engine (COPC 1.0 + Potree 2.x)
// Dynamically targets any NVIDIA GPU (RTX 30/40/50 & RTX PRO workstation cards) with CPU fallback.
// Features:
// - Parallel multi-threaded LAS 1.2-1.4 & LAZ/COPC reading via laz-perf 3.4.0 (Apache-2.0)
// - GPU 63-bit Morton encoding + CUB DeviceRadixSort + single-pass 128^3 voxel-LOD depth
// - Bit-exact multi-threaded C++20 CPU Morton fallback (--cpu-only or automatic without GPU)
// - Single-pass dual export (--format both) writing Potree 2.x and COPC 1.0 (.copc.laz) together
// - Exits with code 42 to delegate to CPU PotreeConverter when Potree-only features exceed scope.

#include "copc_writer.hpp"
#include "gpu_octree.cuh"
#include "las_types.hpp"
#include "laz_io.hpp"

#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#endif

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <future>
#include <iomanip>
#include <iostream>
#include <limits>
#include <queue>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;

namespace {

using las2web::LasFileMeta;
using las2web::OctreeNode;
using las2web::PointXYZ;
using las2web::find_file_idx;
using las2web::finite_or_zero;
using las2web::format_has_gps;
using las2web::format_has_rgb;
using las2web::format_is_extended;
using las2web::gps_offset_for_format;
using las2web::is_virtual_or_cloud_path;
using las2web::kStepSize;
using las2web::rgb_offset_for_format;

constexpr uint32_t kLeafLimit = 10000;
constexpr uint32_t kMaxInternalPoints = 25000;
constexpr uint32_t kRandomInternalPoints = 15000;
constexpr int kMaxDepth = 14;
constexpr size_t kPackBatchPoints = 1048576;  // ~1M pts per parallel pack & flush batch

struct CliOptions {
    std::vector<fs::path> inputs;
    fs::path output_dir;
    fs::path copc_out;
    fs::path chunk_dir;
    std::string format = "potree";  // potree | copc | both
    std::string method = "poisson";
    std::string encoding = "UNCOMPRESSED";
    std::vector<std::string> attributes;
    bool compress_chunks = false;
    bool cpu_only = false;
};

enum class AttrKind {
    Position,
    Intensity,
    ReturnNumber,
    NumberOfReturns,
    Classification,
    ScanAngleRank,
    ScanAngle,
    UserData,
    PointSourceId,
    GpsTime,
    Rgb,
};

struct AttrSpec {
    AttrKind kind;
    const char* name;
    const char* type_name;
    uint32_t num_elements;
    uint32_t element_size;
    uint32_t byte_size;
    double scale;
    bool has_histogram;
};

struct AttrStats {
    std::array<double, 3> min_v = {
        std::numeric_limits<double>::max(),
        std::numeric_limits<double>::max(),
        std::numeric_limits<double>::max()
    };
    std::array<double, 3> max_v = {
        std::numeric_limits<double>::lowest(),
        std::numeric_limits<double>::lowest(),
        std::numeric_limits<double>::lowest()
    };
    std::array<uint64_t, 256> histogram{};
    bool initialized = false;

    void update1(double v) {
        if (!initialized) {
            min_v[0] = max_v[0] = v;
            initialized = true;
        } else {
            if (v < min_v[0]) min_v[0] = v;
            if (v > max_v[0]) max_v[0] = v;
        }
    }

    void update3(double a, double b, double c) {
        if (!initialized) {
            min_v = {a, b, c};
            max_v = {a, b, c};
            initialized = true;
        } else {
            if (a < min_v[0]) min_v[0] = a;
            if (b < min_v[1]) min_v[1] = b;
            if (c < min_v[2]) min_v[2] = c;
            if (a > max_v[0]) max_v[0] = a;
            if (b > max_v[1]) max_v[1] = b;
            if (c > max_v[2]) max_v[2] = c;
        }
    }

    void merge(const AttrStats& other) {
        if (!other.initialized) return;
        if (!initialized) {
            min_v = other.min_v;
            max_v = other.max_v;
            initialized = true;
        } else {
            for (int k = 0; k < 3; ++k) {
                if (other.min_v[k] < min_v[k]) min_v[k] = other.min_v[k];
                if (other.max_v[k] > max_v[k]) max_v[k] = other.max_v[k];
            }
        }
        for (size_t b = 0; b < 256; ++b) {
            histogram[b] += other.histogram[b];
        }
    }
};

struct HierarchyChunk {
    int32_t root_node_idx = 0;
    uint64_t byte_offset = 0;
    uint64_t byte_size = 0;
    struct Entry {
        uint8_t type = 0;       // 0=NORMAL, 1=LEAF, 2=PROXY
        uint8_t child_mask = 0;
        uint32_t num_points = 0;
        uint64_t byte_offset = 0;
        uint64_t byte_size = 0;
    };
    std::vector<Entry> entries;
};

std::string to_lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return s;
}

std::string json_escape(const std::string& s) {
    std::ostringstream oss;
    for (unsigned char c : s) {
        switch (c) {
            case '"': oss << "\\\""; break;
            case '\\': oss << "\\\\"; break;
            case '\b': oss << "\\b"; break;
            case '\f': oss << "\\f"; break;
            case '\n': oss << "\\n"; break;
            case '\r': oss << "\\r"; break;
            case '\t': oss << "\\t"; break;
            default:
                if (c < 0x20) {
                    oss << "\\u" << std::hex << std::setw(4) << std::setfill('0') << static_cast<int>(c) << std::dec;
                } else {
                    oss << static_cast<char>(c);
                }
        }
    }
    return oss.str();
}

uint64_t get_available_physical_ram() {
#ifdef _WIN32
    MEMORYSTATUSEX st{};
    st.dwLength = sizeof(st);
    if (GlobalMemoryStatusEx(&st)) {
        return static_cast<uint64_t>(st.ullAvailPhys);
    }
#endif
    return static_cast<uint64_t>(32ULL) * 1024ULL * 1024ULL * 1024ULL;
}

std::vector<AttrSpec> default_attrs_for_format(uint8_t fmt) {
    std::vector<AttrSpec> attrs;
    attrs.push_back({AttrKind::Position, "position", "int32", 3, 4, 12, 1.0, false});
    attrs.push_back({AttrKind::Intensity, "intensity", "uint16", 1, 2, 2, 1.0, false});
    attrs.push_back({AttrKind::ReturnNumber, "return number", "uint8", 1, 1, 1, 1.0, false});
    attrs.push_back({AttrKind::NumberOfReturns, "number of returns", "uint8", 1, 1, 1, 1.0, false});
    attrs.push_back({AttrKind::Classification, "classification", "uint8", 1, 1, 1, 1.0, true});
    if (format_is_extended(fmt)) {
        attrs.push_back({AttrKind::ScanAngle, "scan angle", "int16", 1, 2, 2, 0.006, false});
    } else {
        attrs.push_back({AttrKind::ScanAngleRank, "scan angle rank", "uint8", 1, 1, 1, 1.0, false});
    }
    attrs.push_back({AttrKind::UserData, "user data", "uint8", 1, 1, 1, 1.0, false});
    attrs.push_back({AttrKind::PointSourceId, "point source id", "uint16", 1, 2, 2, 1.0, false});
    if (format_has_gps(fmt)) {
        attrs.push_back({AttrKind::GpsTime, "gps-time", "double", 1, 8, 8, 1.0, false});
    }
    if (format_has_rgb(fmt)) {
        attrs.push_back({AttrKind::Rgb, "rgb", "uint16", 3, 2, 6, 1.0, false});
    }
    return attrs;
}

bool select_attributes(
    uint8_t fmt,
    const std::vector<std::string>& requested,
    std::vector<AttrSpec>& out_specs,
    std::string& err
) {
    auto all = default_attrs_for_format(fmt);
    if (requested.empty()) {
        out_specs = std::move(all);
        return true;
    }

    out_specs.clear();
    out_specs.push_back(all[0]);  // 'position' is always first
    for (const auto& raw_name : requested) {
        std::string key = to_lower(raw_name);
        if (key == "position") continue;
        bool found = false;
        for (const auto& spec : all) {
            if (key == spec.name) {
                bool dup = false;
                for (const auto& ex : out_specs) {
                    if (ex.kind == spec.kind) { dup = true; break; }
                }
                if (!dup) out_specs.push_back(spec);
                found = true;
                break;
            }
        }
        if (!found) {
            err = "Unsupported or unavailable attribute '" + raw_name + "' for LAS format " + std::to_string(fmt);
            return false;
        }
    }
    return true;
}

bool parse_cli(int argc, char** argv, CliOptions& opt) {
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "-i" || a == "--source") {
            while (i + 1 < argc && argv[i + 1][0] != '-') {
                opt.inputs.emplace_back(argv[++i]);
            }
        } else if ((a == "-o" || a == "--outdir") && i + 1 < argc) {
            opt.output_dir = argv[++i];
        } else if (a == "--copc-out" && i + 1 < argc) {
            opt.copc_out = argv[++i];
        } else if ((a == "-f" || a == "--format") && i + 1 < argc) {
            opt.format = to_lower(argv[++i]);
        } else if (a == "--chunkdir" && i + 1 < argc) {
            opt.chunk_dir = argv[++i];
        } else if ((a == "-m" || a == "--method") && i + 1 < argc) {
            opt.method = argv[++i];
        } else if (a == "--encoding" && i + 1 < argc) {
            opt.encoding = argv[++i];
        } else if (a == "--attributes") {
            while (i + 1 < argc && argv[i + 1][0] != '-') {
                opt.attributes.emplace_back(argv[++i]);
            }
        } else if (a == "--compress-chunks") {
            opt.compress_chunks = true;
        } else if (a == "--cpu-only") {
            opt.cpu_only = true;
        } else if (!a.empty() && a[0] != '-') {
            opt.inputs.emplace_back(a);
        }
    }
    if (opt.inputs.empty()) return false;
    if (opt.format != "potree" && opt.format != "copc" && opt.format != "both") return false;
    if ((opt.format == "potree" || opt.format == "both") && opt.output_dir.empty()) return false;
    if ((opt.format == "copc" || opt.format == "both") && opt.copc_out.empty()) return false;
    return true;
}

void write_attr_value_and_stats(
    const AttrSpec& spec,
    uint8_t fmt,
    const uint8_t* rec,
    uint16_t rec_len,
    uint8_t* dst,
    AttrStats& st
) {
    switch (spec.kind) {
        case AttrKind::Intensity: {
            uint16_t v = 0;
            std::memcpy(&v, rec + 12, 2);
            std::memcpy(dst, &v, 2);
            st.update1(static_cast<double>(v));
            break;
        }
        case AttrKind::ReturnNumber: {
            uint8_t b = rec[14];
            uint8_t v = format_is_extended(fmt) ? (b & 0x0Fu) : (b & 0x07u);
            *dst = v;
            st.update1(static_cast<double>(v));
            break;
        }
        case AttrKind::NumberOfReturns: {
            uint8_t b = rec[14];
            uint8_t v = format_is_extended(fmt) ? ((b >> 4) & 0x0Fu) : ((b >> 3) & 0x07u);
            *dst = v;
            st.update1(static_cast<double>(v));
            break;
        }
        case AttrKind::Classification: {
            uint8_t v = format_is_extended(fmt) ? rec[16] : (rec[15] & 0x1Fu);
            *dst = v;
            st.update1(static_cast<double>(v));
            st.histogram[v]++;
            break;
        }
        case AttrKind::ScanAngleRank: {
            uint8_t v = rec[16];
            *dst = v;
            st.update1(static_cast<double>(v));
            break;
        }
        case AttrKind::ScanAngle: {
            int16_t v = 0;
            std::memcpy(&v, rec + 18, 2);
            std::memcpy(dst, &v, 2);
            st.update1(static_cast<double>(v) * 0.006);
            break;
        }
        case AttrKind::UserData: {
            uint8_t v = rec[17];
            *dst = v;
            st.update1(static_cast<double>(v));
            break;
        }
        case AttrKind::PointSourceId: {
            uint16_t v = 0;
            std::memcpy(&v, rec + (format_is_extended(fmt) ? 20 : 18), 2);
            std::memcpy(dst, &v, 2);
            st.update1(static_cast<double>(v));
            break;
        }
        case AttrKind::GpsTime: {
            double v = 0.0;
            int off = gps_offset_for_format(fmt);
            if (off >= 0 && off + 8 <= rec_len) std::memcpy(&v, rec + off, 8);
            if (!std::isfinite(v)) v = 0.0;
            std::memcpy(dst, &v, 8);
            st.update1(v);
            break;
        }
        case AttrKind::Rgb: {
            uint16_t r = 0, g = 0, b = 0;
            int off = rgb_offset_for_format(fmt);
            if (off >= 0 && off + 6 <= rec_len) {
                std::memcpy(&r, rec + off + 0, 2);
                std::memcpy(&g, rec + off + 2, 2);
                std::memcpy(&b, rec + off + 4, 2);
            }
            std::memcpy(dst + 0, &r, 2);
            std::memcpy(dst + 2, &g, 2);
            std::memcpy(dst + 4, &b, 2);
            st.update3(static_cast<double>(r), static_cast<double>(g), static_cast<double>(b));
            break;
        }
        default:
            break;
    }
}

void build_octree_recursive(
    std::vector<OctreeNode>& nodes,
    int32_t node_idx,
    size_t begin,
    size_t end,
    uint64_t prefix,
    int depth,
    bool use_poisson,
    const std::vector<uint64_t>& morton,
    const std::vector<uint32_t>& orig_idx,
    const std::vector<uint8_t>& voxel_level,
    std::vector<uint8_t>& taken
) {
    nodes[node_idx].depth = depth;

    size_t remaining = 0;
    for (size_t i = begin; i < end; ++i) {
        if (!taken[i]) ++remaining;
    }
    if (remaining == 0) return;

    if (remaining <= kLeafLimit || depth >= kMaxDepth) {
        auto& dst = nodes[node_idx].point_indices;
        dst.reserve(remaining);
        for (size_t i = begin; i < end; ++i) {
            if (!taken[i]) {
                taken[i] = 1;
                dst.push_back(orig_idx[i]);
            }
        }
        return;
    }

    std::vector<size_t> selected_pos;
    if (use_poisson) {
        selected_pos.reserve(std::min<size_t>(remaining, kMaxInternalPoints));
        size_t eligible = 0;
        for (size_t i = begin; i < end; ++i) {
            if (!taken[i] && voxel_level[i] <= depth) ++eligible;
        }
        if (eligible > 0) {
            if (eligible <= kMaxInternalPoints) {
                for (size_t i = begin; i < end; ++i) {
                    if (!taken[i] && voxel_level[i] <= depth) selected_pos.push_back(i);
                }
            } else {
                size_t seen = 0;
                double step = static_cast<double>(eligible) / static_cast<double>(kMaxInternalPoints);
                double next_pick = 0.0;
                for (size_t i = begin; i < end; ++i) {
                    if (!taken[i] && voxel_level[i] <= depth) {
                        if (static_cast<double>(seen) >= next_pick && selected_pos.size() < kMaxInternalPoints) {
                            selected_pos.push_back(i);
                            next_pick += step;
                        }
                        ++seen;
                    }
                }
            }
        } else {
            size_t target = std::min<size_t>(remaining, 2048);
            size_t seen = 0;
            double step = static_cast<double>(remaining) / static_cast<double>(target);
            double next_pick = 0.0;
            for (size_t i = begin; i < end; ++i) {
                if (!taken[i]) {
                    if (static_cast<double>(seen) >= next_pick && selected_pos.size() < target) {
                        selected_pos.push_back(i);
                        next_pick += step;
                    }
                    ++seen;
                }
            }
        }
    } else {
        size_t target = std::min<size_t>(remaining, kRandomInternalPoints);
        selected_pos.reserve(target);
        size_t seen = 0;
        double step = static_cast<double>(remaining) / static_cast<double>(target);
        double next_pick = 0.0;
        for (size_t i = begin; i < end; ++i) {
            if (!taken[i]) {
                if (static_cast<double>(seen) >= next_pick && selected_pos.size() < target) {
                    selected_pos.push_back(i);
                    next_pick += step;
                }
                ++seen;
            }
        }
    }

    auto& dst = nodes[node_idx].point_indices;
    dst.reserve(selected_pos.size());
    for (size_t pos : selected_pos) {
        taken[pos] = 1;
        dst.push_back(orig_idx[pos]);
    }

    if (selected_pos.size() >= remaining) {
        return;
    }

    const int32_t pvx = nodes[node_idx].vx;
    const int32_t pvy = nodes[node_idx].vy;
    const int32_t pvz = nodes[node_idx].vz;

    const int shift = 60 - 3 * depth;
    size_t cur = begin;
    for (int oct = 0; oct < 8; ++oct) {
        size_t next_begin = cur;
        size_t next_end = end;
        if (oct < 7) {
            uint64_t boundary = prefix | (static_cast<uint64_t>(oct + 1) << shift);
            auto it = std::lower_bound(morton.begin() + cur, morton.begin() + end, boundary);
            next_end = static_cast<size_t>(it - morton.begin());
        }
        cur = next_end;
        if (next_begin >= next_end) continue;

        bool has_untaken = false;
        for (size_t i = next_begin; i < next_end; ++i) {
            if (!taken[i]) { has_untaken = true; break; }
        }
        if (!has_untaken) continue;

        int32_t child_idx = static_cast<int32_t>(nodes.size());
        nodes.emplace_back();
        nodes[child_idx].vx = (pvx << 1) | ((oct >> 2) & 1);
        nodes[child_idx].vy = (pvy << 1) | ((oct >> 1) & 1);
        nodes[child_idx].vz = (pvz << 1) | (oct & 1);
        nodes[node_idx].child_mask |= static_cast<uint8_t>(1u << oct);
        nodes[node_idx].children[oct] = child_idx;

        uint64_t child_prefix = prefix | (static_cast<uint64_t>(oct) << shift);
        build_octree_recursive(
            nodes, child_idx, next_begin, next_end, child_prefix, depth + 1,
            use_poisson, morton, orig_idx, voxel_level, taken
        );
    }
}

void build_chunk_bfs(
    const std::vector<OctreeNode>& all_nodes,
    std::vector<HierarchyChunk>& chunks,
    int32_t chunk_idx
) {
    const int32_t chunk_root = chunks[chunk_idx].root_node_idx;
    const int root_depth = all_nodes[chunk_root].depth;
    std::queue<int32_t> q;
    q.push(chunk_root);

    std::vector<std::pair<size_t, int32_t>> proxy_links;

    while (!q.empty()) {
        int32_t u = q.front();
        q.pop();
        const OctreeNode& node = all_nodes[u];
        const int rel_depth = node.depth - root_depth;

        HierarchyChunk::Entry e{};
        if (rel_depth == kStepSize && node.child_mask != 0) {
            e.type = 2;  // PROXY
            e.child_mask = 0;
            e.num_points = 0;
            e.byte_offset = 0;
            e.byte_size = 0;
            proxy_links.push_back({chunks[chunk_idx].entries.size(), u});
        } else {
            e.type = (node.child_mask == 0) ? 1 : 0;
            e.child_mask = node.child_mask;
            e.num_points = static_cast<uint32_t>(node.point_indices.size());
            e.byte_offset = node.octree_byte_offset;
            e.byte_size = node.octree_byte_size;
            for (int oct = 0; oct < 8; ++oct) {
                if (node.child_mask & (1u << oct)) {
                    q.push(node.children[oct]);
                }
            }
        }
        chunks[chunk_idx].entries.push_back(e);
    }

    for (const auto& [entry_pos, child_root_node] : proxy_links) {
        int32_t child_chunk_idx = static_cast<int32_t>(chunks.size());
        chunks.emplace_back();
        chunks[child_chunk_idx].root_node_idx = child_root_node;
        build_chunk_bfs(all_nodes, chunks, child_chunk_idx);
        chunks[chunk_idx].entries[entry_pos].byte_offset = static_cast<uint64_t>(child_chunk_idx);
    }
}

}  // namespace

int main(int argc, char** argv) {
    std::cout << std::unitbuf;

    const auto t_start = std::chrono::steady_clock::now();
    auto elapsed_sec = [&]() {
        return std::chrono::duration<double>(std::chrono::steady_clock::now() - t_start).count();
    };

    CliOptions opt;
    if (!parse_cli(argc, argv, opt)) {
        std::cerr << "Usage: Las2WebCudaConverter -i <files...> [--format potree|copc|both] [-o <potree_outdir>] [--copc-out <file.copc.laz>] [-m poisson|poisson_average|random] [--encoding UNCOMPRESSED] [--attributes ...] [--cpu-only]\n";
        return 1;
    }

    const bool write_potree = (opt.format == "potree" || opt.format == "both");
    const bool write_copc = (opt.format == "copc" || opt.format == "both");

    if (write_potree && opt.encoding != "UNCOMPRESSED") {
        std::cout << "[Engine] BROTLI encoding requested for Potree; delegating to CPU PotreeConverter.\n";
        return las2web::kFallbackExitCode;
    }

    bool use_gpu = false;
    las2web::CudaDeviceSummary gpu{};
    if (!opt.cpu_only) {
        if (las2web::query_best_cuda_device(gpu)) {
            use_gpu = true;
            std::cout << "[CUDA] Active GPU #" << gpu.device_id << ": " << gpu.name
                      << " (SM " << gpu.major << "." << gpu.minor << ", "
                      << (gpu.free_vram_bytes / (1024 * 1024)) << " MiB free / "
                      << (gpu.total_vram_bytes / (1024 * 1024)) << " MiB total)\n";
        } else if (opt.format == "potree") {
            std::cout << "[CUDA] No CUDA-capable NVIDIA GPU detected; delegating Potree to CPU PotreeConverter.\n";
            return las2web::kFallbackExitCode;
        } else {
            std::cout << "[Engine] No CUDA GPU detected; using multi-threaded native CPU Morton engine.\n";
        }
    } else {
        std::cout << "[Engine] CPU-only mode selected; using multi-threaded native CPU Morton engine.\n";
    }

    // Inspect all LAS/LAZ headers
    std::vector<LasFileMeta> metas;
    metas.reserve(opt.inputs.size());
    uint64_t total_points = 0;
    uint64_t total_raw_bytes = 0;
    uint8_t common_fmt = 0;
    double min_src_scale = std::numeric_limits<double>::max();

    for (size_t fi = 0; fi < opt.inputs.size(); ++fi) {
        LasFileMeta m{};
        std::string err;
        if (!las2web::read_las_meta(opt.inputs[fi], m, err)) {
            if (err.rfind("UNSUPPORTED_FORMAT:", 0) == 0 || err == "LAZ_UNSUPPORTED_CHUNK_TABLE") {
                if (opt.format == "potree") {
                    std::cout << "[Engine] " << err << "; delegating to CPU PotreeConverter.\n";
                    return las2web::kFallbackExitCode;
                }
            }
            std::cerr << "[Engine] " << err << "\n";
            return 1;
        }
        if (fi == 0) {
            common_fmt = m.point_format;
        } else if (m.point_format != common_fmt) {
            if (opt.format == "potree") {
                std::cout << "[Engine] Mixed LAS point formats across inputs; delegating to CPU PotreeConverter.\n";
                return las2web::kFallbackExitCode;
            }
            std::cerr << "[Engine] Mixed LAS/LAZ point formats are not supported in native COPC mode yet.\n";
            return 1;
        }
        m.global_point_offset = total_points;
        total_points += m.point_count;
        total_raw_bytes += m.point_count * m.record_length;
        min_src_scale = std::min({min_src_scale, m.sx, m.sy, m.sz});
        metas.push_back(std::move(m));
    }

    if (total_points == 0 || total_points > std::numeric_limits<uint32_t>::max()) {
        std::cerr << "[Engine] Invalid or unsupported point count: " << total_points << "\n";
        return 1;
    }

    std::vector<AttrSpec> attr_specs;
    size_t record_bytes = 0;
    if (write_potree) {
        std::string attr_err;
        if (!select_attributes(common_fmt, opt.attributes, attr_specs, attr_err)) {
            std::cout << "[Engine] " << attr_err << "; delegating to CPU PotreeConverter.\n";
            return las2web::kFallbackExitCode;
        }
        for (const auto& s : attr_specs) record_bytes += s.byte_size;
    }

    // VRAM budget guard: for Potree-only fall back to out-of-core PotreeConverter; for COPC/both switch to CPU Morton
    if (use_gpu) {
        const size_t max_vram_pts = las2web::max_in_vram_points(gpu.free_vram_bytes);
        if (total_points > max_vram_pts) {
            if (opt.format == "potree") {
                std::cout << "[CUDA] Point count (" << total_points << ") exceeds single-pass VRAM budget ("
                          << max_vram_pts << "); delegating to out-of-core CPU PotreeConverter.\n";
                return las2web::kFallbackExitCode;
            }
            std::cout << "[CUDA] Point count (" << total_points << ") exceeds VRAM budget ("
                      << max_vram_pts << "); switching to native CPU Morton engine for COPC.\n";
            use_gpu = false;
        }
    }

    // Host RAM safety guard
    const uint64_t avail_ram = get_available_physical_ram();
    const uint64_t est_host_ram = total_raw_bytes + total_points * 40ULL;
    if (est_host_ram > static_cast<uint64_t>(static_cast<double>(avail_ram) * 0.72)) {
        if (opt.format == "potree") {
            std::cout << "[Engine] Estimated host RAM (" << (est_host_ram / (1024 * 1024))
                      << " MiB) exceeds safe budget (" << (avail_ram * 72 / 100 / (1024 * 1024))
                      << " MiB); delegating to CPU PotreeConverter.\n";
            return las2web::kFallbackExitCode;
        }
        std::cerr << "[Engine] Estimated host RAM (" << (est_host_ram / (1024 * 1024))
                  << " MiB) exceeds safe budget (" << (avail_ram * 72 / 100 / (1024 * 1024))
                  << " MiB) for in-memory COPC conversion.\n";
        return 1;
    }

    const unsigned num_threads = std::max(1u, std::min(16u, std::thread::hardware_concurrency()));
    std::cout << "COUNTING 10% (loading " << total_points << " points with " << num_threads << " threads)\n";

    double g_min_x = std::numeric_limits<double>::max();
    double g_min_y = std::numeric_limits<double>::max();
    double g_min_z = std::numeric_limits<double>::max();
    double g_max_x = std::numeric_limits<double>::lowest();
    double g_max_y = std::numeric_limits<double>::lowest();
    double g_max_z = std::numeric_limits<double>::lowest();

    for (auto& m : metas) {
        const bool cloud_or_virtual = is_virtual_or_cloud_path(m.path);
        if (m.is_laz) {
            double fminx = 0, fminy = 0, fminz = 0, fmaxx = 0, fmaxy = 0, fmaxz = 0;
            std::string err;
            if (!las2web::read_and_decode_laz_file(
                    m, num_threads, cloud_or_virtual,
                    fminx, fminy, fminz, fmaxx, fmaxy, fmaxz, err)) {
                if (err == "LAZ_UNSUPPORTED_CHUNK_TABLE" && opt.format == "potree") {
                    std::cout << "[Engine] " << err << "; delegating to CPU PotreeConverter.\n";
                    return las2web::kFallbackExitCode;
                }
                std::cerr << "[Engine] " << err << "\n";
                return 1;
            }
            if (m.point_count > 0) {
                g_min_x = std::min(g_min_x, fminx);
                g_min_y = std::min(g_min_y, fminy);
                g_min_z = std::min(g_min_z, fminz);
                g_max_x = std::max(g_max_x, fmaxx);
                g_max_y = std::max(g_max_y, fmaxy);
                g_max_z = std::max(g_max_z, fmaxz);
            }
            continue;
        }

        // Uncompressed LAS read
        m.raw_records.resize(static_cast<size_t>(m.point_count * m.record_length));
        const uint64_t pts = m.point_count;
        const size_t rec_len = m.record_length;
        const unsigned nt = static_cast<unsigned>(std::min<uint64_t>(num_threads, std::max<uint64_t>(1, pts / 50000)));
        const uint64_t chunk = (pts + nt - 1) / nt;

        if (cloud_or_virtual) {
            std::cout << "COUNTING 15% (sequential stream read from cloud/virtual drive)\n";
            std::ifstream ifs(m.path, std::ios::binary);
            if (!ifs) {
                std::cerr << "[Engine] Failed to open LAS file: " << m.path.string() << "\n";
                return 1;
            }
            ifs.seekg(static_cast<std::streamoff>(m.offset_to_data), std::ios::beg);
            const uint64_t total_bytes = pts * rec_len;
            uint64_t bytes_read = 0;
            constexpr uint64_t kSeqChunk = 16ULL * 1024ULL * 1024ULL;
            int last_reported = 15;
            while (bytes_read < total_bytes) {
                const uint64_t to_read = std::min<uint64_t>(kSeqChunk, total_bytes - bytes_read);
                ifs.read(reinterpret_cast<char*>(m.raw_records.data() + bytes_read), static_cast<std::streamsize>(to_read));
                if (!ifs) {
                    std::cerr << "[Engine] Short read while streaming LAS from cloud/virtual drive.\n";
                    return 1;
                }
                bytes_read += to_read;
                int pct = 15 + static_cast<int>(bytes_read * 75 / total_bytes);
                if (pct >= last_reported + 15) {
                    last_reported = pct;
                    std::cout << "COUNTING " << pct << "%\n";
                }
            }
        }

        struct ThreadResult {
            double min_x = std::numeric_limits<double>::max();
            double min_y = std::numeric_limits<double>::max();
            double min_z = std::numeric_limits<double>::max();
            double max_x = std::numeric_limits<double>::lowest();
            double max_y = std::numeric_limits<double>::lowest();
            double max_z = std::numeric_limits<double>::lowest();
            bool ok = true;
            std::string err;
        };
        std::vector<ThreadResult> trs(nt);
        std::vector<std::thread> workers;
        workers.reserve(nt);

        for (unsigned ti = 0; ti < nt; ++ti) {
            workers.emplace_back([&, ti]() {
                uint64_t p0 = static_cast<uint64_t>(ti) * chunk;
                uint64_t p1 = std::min<uint64_t>(pts, p0 + chunk);
                if (p0 >= p1) return;

                uint8_t* dst = m.raw_records.data() + p0 * rec_len;
                if (!cloud_or_virtual) {
                    std::ifstream ifs(m.path, std::ios::binary);
                    if (!ifs) {
                        trs[ti].ok = false;
                        trs[ti].err = "Failed to open LAS file in worker thread.";
                        return;
                    }
                    const uint64_t byte_start = static_cast<uint64_t>(m.offset_to_data) + p0 * rec_len;
                    const uint64_t byte_len = (p1 - p0) * rec_len;
                    ifs.seekg(static_cast<std::streamoff>(byte_start), std::ios::beg);
                    ifs.read(reinterpret_cast<char*>(dst), static_cast<std::streamsize>(byte_len));
                    if (!ifs) {
                        trs[ti].ok = false;
                        trs[ti].err = "Short read while reading LAS point records.";
                        return;
                    }
                }

                double lminx = std::numeric_limits<double>::max();
                double lminy = std::numeric_limits<double>::max();
                double lminz = std::numeric_limits<double>::max();
                double lmaxx = std::numeric_limits<double>::lowest();
                double lmaxy = std::numeric_limits<double>::lowest();
                double lmaxz = std::numeric_limits<double>::lowest();
                for (uint64_t k = 0; k < (p1 - p0); ++k) {
                    const uint8_t* rec = dst + k * rec_len;
                    int32_t rx = 0, ry = 0, rz = 0;
                    std::memcpy(&rx, rec + 0, 4);
                    std::memcpy(&ry, rec + 4, 4);
                    std::memcpy(&rz, rec + 8, 4);
                    double wx = rx * m.sx + m.ox;
                    double wy = ry * m.sy + m.oy;
                    double wz = rz * m.sz + m.oz;
                    if (wx < lminx) lminx = wx;
                    if (wy < lminy) lminy = wy;
                    if (wz < lminz) lminz = wz;
                    if (wx > lmaxx) lmaxx = wx;
                    if (wy > lmaxy) lmaxy = wy;
                    if (wz > lmaxz) lmaxz = wz;
                }
                trs[ti].min_x = lminx; trs[ti].max_x = lmaxx;
                trs[ti].min_y = lminy; trs[ti].max_y = lmaxy;
                trs[ti].min_z = lminz; trs[ti].max_z = lmaxz;
            });
        }
        for (auto& w : workers) w.join();

        for (const auto& tr : trs) {
            if (!tr.ok) {
                std::cerr << "[Engine] " << tr.err << "\n";
                return 1;
            }
            if (tr.min_x < g_min_x) g_min_x = tr.min_x;
            if (tr.min_y < g_min_y) g_min_y = tr.min_y;
            if (tr.min_z < g_min_z) g_min_z = tr.min_z;
            if (tr.max_x > g_max_x) g_max_x = tr.max_x;
            if (tr.max_y > g_max_y) g_max_y = tr.max_y;
            if (tr.max_z > g_max_z) g_max_z = tr.max_z;
        }
    }

    const double raw_span = std::max({g_max_x - g_min_x, g_max_y - g_min_y, g_max_z - g_min_z, 1e-6});
    double out_scale = (min_src_scale > 0.0 && std::isfinite(min_src_scale)) ? min_src_scale : 0.001;
    if (raw_span / out_scale > 2.0e9) {
        out_scale = raw_span / 2.0e9;
    }
    const double cube_size = std::max(raw_span, out_scale);
    const double cube_span_int = cube_size / out_scale;
    const double inv_out_scale = 1.0 / out_scale;

    std::vector<PointXYZ> xyz(static_cast<size_t>(total_points));
    for (const auto& m : metas) {
        const uint64_t pts = m.point_count;
        const size_t rec_len = m.record_length;
        const unsigned nt = static_cast<unsigned>(std::min<uint64_t>(num_threads, std::max<uint64_t>(1, pts / 50000)));
        const uint64_t chunk = (pts + nt - 1) / nt;
        std::vector<std::thread> workers;
        workers.reserve(nt);
        for (unsigned ti = 0; ti < nt; ++ti) {
            workers.emplace_back([&, ti]() {
                uint64_t p0 = static_cast<uint64_t>(ti) * chunk;
                uint64_t p1 = std::min<uint64_t>(pts, p0 + chunk);
                for (uint64_t k = p0; k < p1; ++k) {
                    const uint8_t* rec = m.raw_records.data() + k * rec_len;
                    int32_t rx = 0, ry = 0, rz = 0;
                    std::memcpy(&rx, rec + 0, 4);
                    std::memcpy(&ry, rec + 4, 4);
                    std::memcpy(&rz, rec + 8, 4);
                    const double wx = rx * m.sx + m.ox;
                    const double wy = ry * m.sy + m.oy;
                    const double wz = rz * m.sz + m.oz;
                    xyz[static_cast<size_t>(m.global_point_offset + k)] = {
                        static_cast<int32_t>(std::llround((wx - g_min_x) * inv_out_scale)),
                        static_cast<int32_t>(std::llround((wy - g_min_y) * inv_out_scale)),
                        static_cast<int32_t>(std::llround((wz - g_min_z) * inv_out_scale))
                    };
                }
            });
        }
        for (auto& w : workers) w.join();
    }
    const double t_read = elapsed_sec();
    std::cout << "COUNTING 100% (" << total_points << " points loaded in " << std::fixed << std::setprecision(2) << t_read << "s)\n";

    // Morton sort + 128^3 voxel-LOD depth (GPU CUDA or bit-exact CPU fallback)
    std::vector<uint64_t> morton;
    std::vector<uint32_t> orig_idx;
    std::vector<uint8_t> voxel_level;
    if (use_gpu) {
        std::cout << "GPU SORTING 10%\n";
        std::string cuda_err;
        if (!las2web::gpu_morton_sort_and_lod(
                gpu.device_id, xyz, 0, 0, 0, cube_span_int,
                morton, orig_idx, voxel_level, cuda_err)) {
            if (opt.format == "potree") {
                std::cerr << "[CUDA] " << cuda_err << " -> falling back to CPU PotreeConverter.\n";
                return las2web::kFallbackExitCode;
            }
            std::cerr << "[CUDA] " << cuda_err << " -> switching to native CPU Morton engine.\n";
            las2web::cpu_morton_sort_and_lod(
                xyz, 0, 0, 0, cube_span_int, num_threads,
                morton, orig_idx, voxel_level
            );
        }
        const double t_sort = elapsed_sec() - t_read;
        std::cout << "GPU SORTING 100% (elapsed " << std::fixed << std::setprecision(2) << t_sort << "s)\n";
    } else {
        std::cout << "GPU SORTING 10% (native CPU Morton sort, " << num_threads << " threads)\n";
        las2web::cpu_morton_sort_and_lod(
            xyz, 0, 0, 0, cube_span_int, num_threads,
            morton, orig_idx, voxel_level
        );
        const double t_sort = elapsed_sec() - t_read;
        std::cout << "GPU SORTING 100% (CPU elapsed " << std::fixed << std::setprecision(2) << t_sort << "s)\n";
    }

    // Build shared additive multi-level octree (tracking Potree Morton + COPC VoxelKey vx,vy,vz)
    std::cout << "INDEXING 10%\n";
    const double t_idx_start = elapsed_sec();
    const bool use_poisson = (opt.method != "random");
    const size_t n = morton.size();
    std::vector<uint8_t> taken(n, 0);

    std::vector<OctreeNode> nodes;
    nodes.emplace_back();
    nodes[0].depth = 0;
    nodes[0].vx = 0; nodes[0].vy = 0; nodes[0].vz = 0;

    if (n <= kLeafLimit) {
        nodes[0].point_indices.reserve(n);
        for (size_t i = 0; i < n; ++i) {
            taken[i] = 1;
            nodes[0].point_indices.push_back(orig_idx[i]);
        }
    } else {
        std::vector<size_t> root_sel;
        if (use_poisson) {
            size_t eligible = 0;
            for (size_t i = 0; i < n; ++i) {
                if (voxel_level[i] == 0) ++eligible;
            }
            if (eligible > 0 && eligible <= kMaxInternalPoints) {
                root_sel.reserve(eligible);
                for (size_t i = 0; i < n; ++i) {
                    if (voxel_level[i] == 0) root_sel.push_back(i);
                }
            } else {
                const size_t pool = (eligible > 0) ? eligible : n;
                const size_t target = std::min<size_t>(pool, eligible > 0 ? kMaxInternalPoints : 2048);
                root_sel.reserve(target);
                size_t seen = 0;
                double step = static_cast<double>(pool) / static_cast<double>(target);
                double next_pick = 0.0;
                for (size_t i = 0; i < n; ++i) {
                    if (eligible == 0 || voxel_level[i] == 0) {
                        if (static_cast<double>(seen) >= next_pick && root_sel.size() < target) {
                            root_sel.push_back(i);
                            next_pick += step;
                        }
                        ++seen;
                    }
                }
            }
        } else {
            size_t target = std::min<size_t>(n, kRandomInternalPoints);
            root_sel.reserve(target);
            double step = static_cast<double>(n) / static_cast<double>(target);
            for (size_t k = 0; k < target; ++k) {
                root_sel.push_back(static_cast<size_t>(k * step));
            }
        }

        nodes[0].point_indices.reserve(root_sel.size());
        for (size_t pos : root_sel) {
            taken[pos] = 1;
            nodes[0].point_indices.push_back(orig_idx[pos]);
        }

        struct SubtreeTask {
            int oct = 0;
            size_t begin = 0;
            size_t end = 0;
            uint64_t prefix = 0;
            std::vector<OctreeNode> local_nodes;
        };
        std::vector<SubtreeTask> subtrees;
        const int shift0 = 60;
        size_t cur = 0;
        for (int oct = 0; oct < 8; ++oct) {
            size_t nb = cur;
            size_t ne = n;
            if (oct < 7) {
                uint64_t boundary = static_cast<uint64_t>(oct + 1) << shift0;
                auto it = std::lower_bound(morton.begin() + cur, morton.begin() + n, boundary);
                ne = static_cast<size_t>(it - morton.begin());
            }
            cur = ne;
            if (nb >= ne) continue;
            bool has_untaken = false;
            for (size_t i = nb; i < ne; ++i) {
                if (!taken[i]) { has_untaken = true; break; }
            }
            if (!has_untaken) continue;
            SubtreeTask st{};
            st.oct = oct;
            st.begin = nb;
            st.end = ne;
            st.prefix = static_cast<uint64_t>(oct) << shift0;
            subtrees.push_back(std::move(st));
        }

        std::vector<std::future<void>> futs;
        futs.reserve(subtrees.size());
        for (auto& st : subtrees) {
            futs.push_back(std::async(std::launch::async, [&]() {
                st.local_nodes.emplace_back();
                st.local_nodes[0].vx = (st.oct >> 2) & 1;
                st.local_nodes[0].vy = (st.oct >> 1) & 1;
                st.local_nodes[0].vz = st.oct & 1;
                build_octree_recursive(
                    st.local_nodes, 0, st.begin, st.end, st.prefix, 1,
                    use_poisson, morton, orig_idx, voxel_level, taken
                );
            }));
        }
        for (auto& f : futs) f.get();

        for (auto& st : subtrees) {
            const int32_t offset = static_cast<int32_t>(nodes.size());
            nodes[0].child_mask |= static_cast<uint8_t>(1u << st.oct);
            nodes[0].children[st.oct] = offset;
            for (auto& ln : st.local_nodes) {
                for (int c = 0; c < 8; ++c) {
                    if (ln.children[c] >= 0) ln.children[c] += offset;
                }
                nodes.push_back(std::move(ln));
            }
        }
    }

    // Free sort arrays immediately
    std::vector<uint64_t>().swap(morton);
    std::vector<uint32_t>().swap(orig_idx);
    std::vector<uint8_t>().swap(voxel_level);
    std::vector<uint8_t>().swap(taken);

    // BFS order & max depth
    std::vector<int32_t> bfs_order;
    bfs_order.reserve(nodes.size());
    std::queue<int32_t> bq;
    bq.push(0);
    int max_depth = 0;
    uint64_t running_offset = 0;
    while (!bq.empty()) {
        int32_t u = bq.front();
        bq.pop();
        bfs_order.push_back(u);
        if (nodes[u].depth > max_depth) max_depth = nodes[u].depth;
        if (write_potree) {
            nodes[u].octree_byte_offset = running_offset;
            nodes[u].octree_byte_size = static_cast<uint64_t>(nodes[u].point_indices.size()) * record_bytes;
            running_offset += nodes[u].octree_byte_size;
        }
        for (int oct = 0; oct < 8; ++oct) {
            if (nodes[u].child_mask & (1u << oct)) bq.push(nodes[u].children[oct]);
        }
    }

    const double t_tree = elapsed_sec() - t_idx_start;
    std::cout << "INDEXING 60% (" << nodes.size() << " nodes, depth " << max_depth << ", built in "
              << std::fixed << std::setprecision(2) << t_tree << "s)\n";

    // Output 1: Potree 2.x
    if (write_potree) {
        std::vector<AttrStats> global_stats(attr_specs.size());
        fs::create_directories(opt.output_dir);
        const fs::path octree_path = opt.output_dir / "octree.bin";
        const double t_write_start = elapsed_sec();
        {
            std::ofstream ofs(octree_path, std::ios::binary);
            if (!ofs) {
                std::cerr << "[Engine] Failed to open output octree.bin for writing.\n";
                return 1;
            }

            std::vector<size_t> attr_offsets(attr_specs.size(), 0);
            {
                size_t off = 0;
                for (size_t ai = 0; ai < attr_specs.size(); ++ai) {
                    attr_offsets[ai] = off;
                    off += attr_specs[ai].byte_size;
                }
            }

            const bool single_file = (metas.size() == 1);
            std::vector<uint8_t> batch_buf;
            std::vector<int32_t> batch_nodes;
            std::vector<size_t> batch_buf_offsets;
            size_t batch_pts = 0;

            auto flush_batch = [&]() {
                if (batch_nodes.empty()) return;
                batch_buf.resize(batch_pts * record_bytes);
                const unsigned nt = static_cast<unsigned>(std::min<size_t>(num_threads, batch_nodes.size()));
                std::vector<std::vector<AttrStats>> thread_stats(nt, std::vector<AttrStats>(attr_specs.size()));
                std::vector<std::thread> workers;
                workers.reserve(nt);

                for (unsigned ti = 0; ti < nt; ++ti) {
                    workers.emplace_back([&, ti]() {
                        auto& local_st = thread_stats[ti];
                        for (size_t bi = ti; bi < batch_nodes.size(); bi += nt) {
                            const auto& node = nodes[batch_nodes[bi]];
                            uint8_t* out_ptr = batch_buf.data() + batch_buf_offsets[bi];
                            for (uint32_t gidx : node.point_indices) {
                                const PointXYZ& p = xyz[gidx];
                                std::memcpy(out_ptr + 0, &p.x, 4);
                                std::memcpy(out_ptr + 4, &p.y, 4);
                                std::memcpy(out_ptr + 8, &p.z, 4);

                                size_t fi = single_file ? 0 : find_file_idx(metas, gidx);
                                const auto& mf = metas[fi];
                                const uint8_t* rec = mf.raw_records.data() +
                                    static_cast<size_t>(gidx - mf.global_point_offset) * mf.record_length;

                                for (size_t ai = 1; ai < attr_specs.size(); ++ai) {
                                    write_attr_value_and_stats(
                                        attr_specs[ai], mf.point_format, rec, mf.record_length,
                                        out_ptr + attr_offsets[ai], local_st[ai]
                                    );
                                }
                                out_ptr += record_bytes;
                            }
                        }
                    });
                }
                for (auto& w : workers) w.join();

                for (unsigned ti = 0; ti < nt; ++ti) {
                    for (size_t ai = 1; ai < attr_specs.size(); ++ai) {
                        global_stats[ai].merge(thread_stats[ti][ai]);
                    }
                }

                ofs.write(reinterpret_cast<const char*>(batch_buf.data()), static_cast<std::streamsize>(batch_buf.size()));
                batch_nodes.clear();
                batch_buf_offsets.clear();
                batch_pts = 0;
            };

            for (int32_t u : bfs_order) {
                const size_t cnt = nodes[u].point_indices.size();
                if (cnt == 0) continue;
                if (!batch_nodes.empty() && batch_pts + cnt > kPackBatchPoints) {
                    flush_batch();
                }
                batch_nodes.push_back(u);
                batch_buf_offsets.push_back(batch_pts * record_bytes);
                batch_pts += cnt;
            }
            flush_batch();
            if (!ofs) {
                std::cerr << "[Engine] Write error while flushing octree.bin.\n";
                return 1;
            }
        }

        std::cout << "MERGING 50%\n";
        std::vector<HierarchyChunk> chunks;
        chunks.emplace_back();
        chunks[0].root_node_idx = 0;
        build_chunk_bfs(nodes, chunks, 0);

        uint64_t chunk_off = 0;
        for (auto& ch : chunks) {
            ch.byte_offset = chunk_off;
            ch.byte_size = static_cast<uint64_t>(ch.entries.size()) * 22ULL;
            chunk_off += ch.byte_size;
        }

        const fs::path hierarchy_path = opt.output_dir / "hierarchy.bin";
        {
            std::ofstream ofs(hierarchy_path, std::ios::binary);
            for (const auto& ch : chunks) {
                for (const auto& e : ch.entries) {
                    uint64_t out_off = e.byte_offset;
                    uint64_t out_sz = e.byte_size;
                    if (e.type == 2) {
                        const auto& target_ch = chunks[static_cast<size_t>(e.byte_offset)];
                        out_off = target_ch.byte_offset;
                        out_sz = target_ch.byte_size;
                    }
                    ofs.write(reinterpret_cast<const char*>(&e.type), 1);
                    ofs.write(reinterpret_cast<const char*>(&e.child_mask), 1);
                    ofs.write(reinterpret_cast<const char*>(&e.num_points), 4);
                    ofs.write(reinterpret_cast<const char*>(&out_off), 8);
                    ofs.write(reinterpret_cast<const char*>(&out_sz), 8);
                }
            }
            if (!ofs) {
                std::cerr << "[Engine] Write error while writing hierarchy.bin.\n";
                return 1;
            }
        }

        const uint64_t first_chunk_size = chunks.empty() ? 0 : chunks[0].byte_size;
        const double spacing = cube_size / 128.0;
        const fs::path meta_path = opt.output_dir / "metadata.json";
        {
            std::ofstream ofs(meta_path);
            ofs << std::setprecision(12);
            ofs << "{\n"
                << "  \"version\": \"2.0\",\n"
                << "  \"name\": \"" << json_escape(opt.inputs.front().stem().string()) << "\",\n"
                << "  \"description\": \"Generated by Las2Web Native Engine\",\n"
                << "  \"points\": " << total_points << ",\n"
                << "  \"projection\": \"\",\n"
                << "  \"hierarchy\": {\n"
                << "    \"firstChunkSize\": " << first_chunk_size << ",\n"
                << "    \"stepSize\": " << kStepSize << ",\n"
                << "    \"depth\": " << max_depth << "\n"
                << "  },\n"
                << "  \"offset\": [" << finite_or_zero(g_min_x) << ", " << finite_or_zero(g_min_y) << ", " << finite_or_zero(g_min_z) << "],\n"
                << "  \"scale\": [" << out_scale << ", " << out_scale << ", " << out_scale << "],\n"
                << "  \"spacing\": " << spacing << ",\n"
                << "  \"boundingBox\": {\n"
                << "    \"min\": [" << finite_or_zero(g_min_x) << ", " << finite_or_zero(g_min_y) << ", " << finite_or_zero(g_min_z) << "],\n"
                << "    \"max\": [" << finite_or_zero(g_min_x + cube_size) << ", " << finite_or_zero(g_min_y + cube_size) << ", " << finite_or_zero(g_min_z + cube_size) << "]\n"
                << "  },\n"
                << "  \"encoding\": \"DEFAULT\",\n"
                << "  \"attributes\": [\n";

            for (size_t ai = 0; ai < attr_specs.size(); ++ai) {
                const auto& s = attr_specs[ai];
                const auto& st = global_stats[ai];
                ofs << "    {\n"
                    << "      \"name\": \"" << s.name << "\",\n"
                    << "      \"description\": \"\",\n"
                    << "      \"size\": " << s.byte_size << ",\n"
                    << "      \"numElements\": " << s.num_elements << ",\n"
                    << "      \"elementSize\": " << s.element_size << ",\n"
                    << "      \"type\": \"" << s.type_name << "\",\n";
                if (s.has_histogram) {
                    ofs << "      \"histogram\": [";
                    for (size_t b = 0; b < 256; ++b) {
                        if (b > 0) ofs << ", ";
                        ofs << st.histogram[b];
                    }
                    ofs << "],\n";
                }
                if (s.kind == AttrKind::Position) {
                    ofs << "      \"min\": [" << finite_or_zero(g_min_x) << ", " << finite_or_zero(g_min_y) << ", " << finite_or_zero(g_min_z) << "],\n"
                        << "      \"max\": [" << finite_or_zero(g_max_x) << ", " << finite_or_zero(g_max_y) << ", " << finite_or_zero(g_max_z) << "],\n"
                        << "      \"scale\": [1, 1, 1],\n"
                        << "      \"offset\": [0, 0, 0]\n";
                } else if (s.num_elements == 3) {
                    ofs << "      \"min\": [" << finite_or_zero(st.initialized ? st.min_v[0] : 0.0) << ", "
                        << finite_or_zero(st.initialized ? st.min_v[1] : 0.0) << ", "
                        << finite_or_zero(st.initialized ? st.min_v[2] : 0.0) << "],\n"
                        << "      \"max\": [" << finite_or_zero(st.initialized ? st.max_v[0] : 0.0) << ", "
                        << finite_or_zero(st.initialized ? st.max_v[1] : 0.0) << ", "
                        << finite_or_zero(st.initialized ? st.max_v[2] : 0.0) << "],\n"
                        << "      \"scale\": [1, 1, 1],\n"
                        << "      \"offset\": [0, 0, 0]\n";
                } else {
                    ofs << "      \"min\": [" << finite_or_zero(st.initialized ? st.min_v[0] : 0.0) << "],\n"
                        << "      \"max\": [" << finite_or_zero(st.initialized ? st.max_v[0] : 0.0) << "],\n"
                        << "      \"scale\": [" << s.scale << "],\n"
                        << "      \"offset\": [0]\n";
                }
                ofs << "    }" << (ai + 1 < attr_specs.size() ? "," : "") << "\n";
            }

            ofs << "  ]\n"
                << "}\n";
        }

        const double t_potree = elapsed_sec() - t_write_start;
        std::cout << "MERGING 100% (Potree write " << std::fixed << std::setprecision(2) << t_potree
                  << "s, chunks=" << chunks.size() << ")\n";
    }

    // Free xyz buffer before COPC write to minimize peak host RAM
    std::vector<PointXYZ>().swap(xyz);

    // Output 2: COPC 1.0 (.copc.laz)
    if (write_copc) {
        const double t_copc_start = elapsed_sec();
        const auto copc_res = las2web::write_copc_file(
            opt.copc_out, metas, common_fmt, xyz, nodes, bfs_order,
            total_points, g_min_x, g_min_y, g_min_z, cube_size, out_scale, num_threads
        );
        if (!copc_res.ok) {
            std::cerr << "[COPC] " << copc_res.error << "\n";
            return 1;
        }
        const double t_copc = elapsed_sec() - t_copc_start;
        const double ratio = (total_raw_bytes > 0)
            ? (100.0 * static_cast<double>(copc_res.file_size_bytes) / static_cast<double>(total_raw_bytes))
            : 0.0;
        std::cout << "COPC done in " << std::fixed << std::setprecision(2) << t_copc
                  << "s (Format " << static_cast<int>(copc_res.target_format)
                  << ", " << std::setprecision(1) << ratio << "% of raw LAS size)\n";
    }

    const double t_total = elapsed_sec();
    std::cout << "total points: " << total_points << "\n";
    std::cout << "duration(total): " << std::fixed << std::setprecision(2) << t_total << "s\n";
    return 0;
}
