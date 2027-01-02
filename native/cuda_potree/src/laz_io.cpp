#include "laz_io.hpp"

#include <lazperf/lazperf.hpp>
#include <lazperf/vlr.hpp>

#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#endif

#include <algorithm>
#include <cstring>
#include <cwctype>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>
#include <thread>
#include <vector>

namespace las2web {

bool is_virtual_or_cloud_path(const fs::path& p) {
#ifdef _WIN32
    fs::path check_path = p;
    const std::wstring wp = p.wstring();

    // Resolve NTFS directory junctions / symlinks so cloud targets (e.g. Google Drive, OneDrive)
    // accessed through ASCII temp junctions are detected accurately.
    HANDLE h = CreateFileW(
        wp.c_str(),
        0,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,
        nullptr
    );
    if (h != INVALID_HANDLE_VALUE) {
        std::wstring buf(512, L'\0');
        DWORD len = GetFinalPathNameByHandleW(h, buf.data(), static_cast<DWORD>(buf.size()), FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
        if (len >= buf.size()) {
            buf.resize(len + 1, L'\0');
            len = GetFinalPathNameByHandleW(h, buf.data(), static_cast<DWORD>(buf.size()), FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
        }
        CloseHandle(h);
        if (len > 0 && len < buf.size()) {
            buf.resize(len);
            if (buf.rfind(L"\\\\?\\UNC\\", 0) == 0) {
                buf = L"\\\\" + buf.substr(8);
            } else if (buf.rfind(L"\\\\?\\", 0) == 0) {
                buf = buf.substr(4);
            }
            check_path = fs::path(buf);
        }
    }

    const fs::path* cands[2] = {&p, &check_path};
    for (const fs::path* cand : cands) {
        const DWORD attrs = GetFileAttributesW(cand->wstring().c_str());
        if (attrs != INVALID_FILE_ATTRIBUTES) {
            constexpr DWORD kCloudFlags =
                FILE_ATTRIBUTE_OFFLINE |
                0x00040000u |  // FILE_ATTRIBUTE_RECALL_ON_OPEN
                0x00400000u;   // FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
            if ((attrs & kCloudFlags) != 0) {
                return true;
            }
        }
    }

    const std::wstring root = check_path.root_path().wstring();
    if (!root.empty()) {
        const UINT drive_type = GetDriveTypeW(root.c_str());
        if (drive_type == DRIVE_REMOTE || drive_type == DRIVE_REMOVABLE) {
            return true;
        }
        wchar_t vol_name[256]{};
        wchar_t fs_name[64]{};
        if (GetVolumeInformationW(root.c_str(), vol_name, 256, nullptr, nullptr, nullptr, fs_name, 64)) {
            std::wstring vlow(vol_name);
            std::transform(vlow.begin(), vlow.end(), vlow.begin(), ::towlower);
            if (vlow.find(L"google drive") != std::wstring::npos ||
                vlow.find(L"googledrive") != std::wstring::npos) {
                return true;
            }
        }
    }
#else
    (void)p;
#endif
    return false;
}

bool read_las_meta(const fs::path& p, LasFileMeta& out, std::string& err) {
    std::ifstream ifs(p, std::ios::binary);
    if (!ifs) {
        err = "Failed to open LAS/LAZ file: " + p.string();
        return false;
    }
    LasPublicHeaderPrefix h{};
    ifs.read(reinterpret_cast<char*>(&h), sizeof(h));
    if (!ifs || std::memcmp(h.signature, "LASF", 4) != 0) {
        err = "Invalid LASF signature: " + p.string();
        return false;
    }

    const int bit7 = (h.point_data_format >> 7) & 1;
    const int bit6 = (h.point_data_format >> 6) & 1;
    if (bit7 == 1 && bit6 == 1) {
        err = "UNSUPPORTED_FORMAT:old_compressed";
        return false;
    }
    const bool is_laz = (bit7 ^ bit6) != 0;
    const uint8_t fmt = h.point_data_format & 0x3Fu;
    if (!is_supported_format(fmt)) {
        err = "UNSUPPORTED_FORMAT:" + std::to_string(fmt);
        return false;
    }

    uint64_t count = h.legacy_num_points;
    if (h.version_major == 1 && h.version_minor >= 4 && h.header_size >= 375) {
        ifs.seekg(247, std::ios::beg);
        uint64_t ext_count = 0;
        ifs.read(reinterpret_cast<char*>(&ext_count), sizeof(ext_count));
        if (ifs && ext_count > 0) count = ext_count;
    }

    const uint16_t min_rec_len = base_record_length(fmt);
    if (h.point_data_record_length < min_rec_len) {
        err = "Invalid record length in LAS header: " + p.string();
        return false;
    }

    out = LasFileMeta{};
    out.path = p;
    out.point_count = count;
    out.offset_to_data = h.offset_to_point_data;
    out.header_size = h.header_size;
    out.global_encoding = h.global_encoding;
    out.num_vlrs = h.num_vlrs;
    out.version_major = h.version_major;
    out.version_minor = h.version_minor;
    out.point_format = fmt;
    out.record_length = h.point_data_record_length;
    out.is_laz = is_laz;
    out.sx = h.x_scale; out.sy = h.y_scale; out.sz = h.z_scale;
    out.ox = h.x_offset; out.oy = h.y_offset; out.oz = h.z_offset;
    out.min_x = h.min_x; out.min_y = h.min_y; out.min_z = h.min_z;
    out.max_x = h.max_x; out.max_y = h.max_y; out.max_z = h.max_z;

    // Parse VLRs to extract LAZ VLR (22204) and optional WKT CRS VLR (2112).
    if (h.num_vlrs > 0 && h.header_size > 0) {
        ifs.clear();
        ifs.seekg(static_cast<std::streamoff>(h.header_size), std::ios::beg);
        for (uint32_t vi = 0; vi < h.num_vlrs; ++vi) {
            uint8_t vhdr[54]{};
            ifs.read(reinterpret_cast<char*>(vhdr), sizeof(vhdr));
            if (!ifs) break;

            char uid_buf[17]{};
            std::memcpy(uid_buf, vhdr + 2, 16);
            std::string user_id(uid_buf);

            uint16_t record_id = 0;
            uint16_t data_len = 0;
            std::memcpy(&record_id, vhdr + 18, 2);
            std::memcpy(&data_len, vhdr + 20, 2);

            if (user_id == "laszip encoded" && record_id == 22204) {
                out.laz_vlr_data.resize(data_len);
                if (data_len > 0) {
                    ifs.read(reinterpret_cast<char*>(out.laz_vlr_data.data()), data_len);
                }
            } else if (user_id == "LASF_Projection" && record_id == 2112) {
                out.wkt_crs_vlr.resize(data_len);
                if (data_len > 0) {
                    ifs.read(reinterpret_cast<char*>(out.wkt_crs_vlr.data()), data_len);
                }
            } else {
                ifs.seekg(static_cast<std::streamoff>(data_len), std::ios::cur);
            }
            if (!ifs) break;
        }
    }

    if (out.is_laz && out.laz_vlr_data.size() < 34) {
        err = "Missing or truncated laszip VLR in LAZ file: " + p.string();
        return false;
    }

    return true;
}

bool read_and_decode_laz_file(
    LasFileMeta& m,
    unsigned num_threads,
    bool cloud_or_virtual,
    double& out_min_x, double& out_min_y, double& out_min_z,
    double& out_max_x, double& out_max_y, double& out_max_z,
    std::string& err
) {
    out_min_x = out_min_y = out_min_z = std::numeric_limits<double>::max();
    out_max_x = out_max_y = out_max_z = std::numeric_limits<double>::lowest();

    if (m.point_count == 0) {
        m.raw_records.clear();
        return true;
    }

    lazperf::laz_vlr laz_vlr;
    laz_vlr.fill(reinterpret_cast<const char*>(m.laz_vlr_data.data()), m.laz_vlr_data.size());
    if (!laz_vlr.valid()) {
        err = "Invalid laszip VLR in LAZ file: " + m.path.string();
        return false;
    }
    if ((m.point_format <= 5 && laz_vlr.compressor != 2) ||
        (m.point_format > 5 && laz_vlr.compressor != 3)) {
        err = "UNSUPPORTED_FORMAT:laz_compressor_mismatch";
        return false;
    }

    std::ifstream ifs(m.path, std::ios::binary);
    if (!ifs) {
        err = "Failed to open LAZ file: " + m.path.string();
        return false;
    }

    // Read 8-byte chunk table offset at start of point data section
    ifs.seekg(static_cast<std::streamoff>(m.offset_to_data), std::ios::beg);
    int64_t chunk_table_offset = 0;
    ifs.read(reinterpret_cast<char*>(&chunk_table_offset), sizeof(chunk_table_offset));
    if (!ifs || chunk_table_offset <= static_cast<int64_t>(m.offset_to_data + 8)) {
        err = "LAZ_UNSUPPORTED_CHUNK_TABLE";
        return false;
    }

    const uint64_t first_chunk_off = static_cast<uint64_t>(m.offset_to_data) + 8ULL;
    const uint64_t compressed_data_bytes = static_cast<uint64_t>(chunk_table_offset) - first_chunk_off;

    // Read chunk table header + compressed table bytes
    ifs.seekg(static_cast<std::streamoff>(chunk_table_offset), std::ios::beg);
    uint32_t ct_version = 0;
    uint32_t ct_count = 0;
    ifs.read(reinterpret_cast<char*>(&ct_version), sizeof(ct_version));
    ifs.read(reinterpret_cast<char*>(&ct_count), sizeof(ct_count));
    if (!ifs || ct_version != 0 || ct_count == 0) {
        err = "LAZ_INVALID_CHUNK_TABLE";
        return false;
    }

    // Determine upper bound of chunk table bytes (read to EOF or max 64 MiB)
    ifs.seekg(0, std::ios::end);
    const int64_t file_size = static_cast<int64_t>(ifs.tellg());
    const int64_t table_start = chunk_table_offset + 8;
    if (file_size <= table_start) {
        err = "Truncated LAZ chunk table.";
        return false;
    }
    const size_t table_bytes = static_cast<size_t>(std::min<int64_t>(file_size - table_start, 64LL * 1024 * 1024));
    std::vector<uint8_t> table_buf(table_bytes);
    ifs.seekg(static_cast<std::streamoff>(table_start), std::ios::beg);
    ifs.read(reinterpret_cast<char*>(table_buf.data()), static_cast<std::streamsize>(table_bytes));
    ifs.clear();

    const bool is_variable = (laz_vlr.chunk_size == lazperf::VariableChunkSize);
    std::vector<lazperf::chunk> raw_chunks;
    try {
        size_t pos = 0;
        lazperf::InputCb ct_cb = [&](unsigned char* dst, size_t len) {
            if (pos + len > table_buf.size()) {
                std::memset(dst, 0, len);
                pos = table_buf.size();
                return;
            }
            std::memcpy(dst, table_buf.data() + pos, len);
            pos += len;
        };
        raw_chunks = lazperf::decompress_chunk_table(ct_cb, ct_count, is_variable);
    } catch (const std::exception& e) {
        err = std::string("Failed to decompress LAZ chunk table: ") + e.what();
        return false;
    }

    struct ChunkSpan {
        uint64_t file_offset = 0;
        uint64_t comp_size = 0;
        uint64_t start_pt = 0;
        uint64_t count = 0;
    };
    std::vector<ChunkSpan> spans;
    spans.reserve(ct_count);
    uint64_t cur_off = first_chunk_off;
    uint64_t cur_pt = 0;
    uint64_t rem_pts = m.point_count;
    for (uint32_t ci = 0; ci < ct_count; ++ci) {
        const uint64_t comp_sz = raw_chunks[ci].offset;
        uint64_t pt_cnt = 0;
        if (is_variable) {
            pt_cnt = raw_chunks[ci].count;
        } else {
            pt_cnt = std::min<uint64_t>(rem_pts, laz_vlr.chunk_size);
            rem_pts -= pt_cnt;
        }
        if (cur_off + comp_sz > static_cast<uint64_t>(chunk_table_offset)) {
            err = "LAZ chunk exceeds chunk table offset boundary.";
            return false;
        }
        if (cur_pt + pt_cnt > m.point_count) {
            err = "LAZ chunk point count exceeds header point count.";
            return false;
        }
        spans.push_back({cur_off, comp_sz, cur_pt, pt_cnt});
        cur_off += comp_sz;
        cur_pt += pt_cnt;
    }
    if (cur_pt != m.point_count) {
        err = "LAZ chunk table total points mismatch header.";
        return false;
    }

    // If cloud/virtual drive, sequentially stream the compressed region ONCE into RAM, then parallel-decode.
    std::vector<uint8_t> compressed_buf;
    if (cloud_or_virtual) {
        std::cout << "COUNTING 15% (sequential stream read compressed LAZ from cloud/virtual drive)\n";
        compressed_buf.resize(static_cast<size_t>(compressed_data_bytes));
        ifs.seekg(static_cast<std::streamoff>(first_chunk_off), std::ios::beg);
        uint64_t bytes_read = 0;
        constexpr uint64_t kSeqChunk = 16ULL * 1024ULL * 1024ULL;
        int last_reported = 15;
        while (bytes_read < compressed_data_bytes) {
            const uint64_t to_read = std::min<uint64_t>(kSeqChunk, compressed_data_bytes - bytes_read);
            ifs.read(reinterpret_cast<char*>(compressed_buf.data() + bytes_read), static_cast<std::streamsize>(to_read));
            if (!ifs) {
                err = "Short read while streaming LAZ from cloud/virtual drive.";
                return false;
            }
            bytes_read += to_read;
            int pct = 15 + static_cast<int>(bytes_read * 45 / std::max<uint64_t>(1, compressed_data_bytes));
            if (pct >= last_reported + 15) {
                last_reported = pct;
                std::cout << "COUNTING " << pct << "%\n";
            }
        }
    }
    ifs.close();

    // Allocate output uncompressed record buffer
    m.raw_records.resize(static_cast<size_t>(m.point_count * m.record_length));
    const uint16_t rec_len = m.record_length;
    const uint16_t base_len = base_record_length(m.point_format);
    const size_t eb_count = (rec_len > base_len) ? static_cast<size_t>(rec_len - base_len) : 0;
    const unsigned nt = std::max(1u, std::min(num_threads, static_cast<unsigned>(spans.size())));

    std::cout << "COUNTING 60% (parallel decompressing " << spans.size() << " LAZ chunks with " << nt << " threads)\n";

    struct WorkerRes {
        double min_x = std::numeric_limits<double>::max();
        double min_y = std::numeric_limits<double>::max();
        double min_z = std::numeric_limits<double>::max();
        double max_x = std::numeric_limits<double>::lowest();
        double max_y = std::numeric_limits<double>::lowest();
        double max_z = std::numeric_limits<double>::lowest();
        bool ok = true;
        std::string err;
    };
    std::vector<WorkerRes> wrs(nt);
    std::vector<std::thread> workers;
    workers.reserve(nt);

    for (unsigned ti = 0; ti < nt; ++ti) {
        workers.emplace_back([&, ti]() {
            try {
                std::ifstream local_ifs;
                std::vector<uint8_t> local_comp;
                if (!cloud_or_virtual) {
                    local_ifs.open(m.path, std::ios::binary);
                    if (!local_ifs) {
                        wrs[ti].ok = false;
                        wrs[ti].err = "Failed to open LAZ file in worker thread.";
                        return;
                    }
                }

                double lminx = std::numeric_limits<double>::max();
                double lminy = std::numeric_limits<double>::max();
                double lminz = std::numeric_limits<double>::max();
                double lmaxx = std::numeric_limits<double>::lowest();
                double lmaxy = std::numeric_limits<double>::lowest();
                double lmaxz = std::numeric_limits<double>::lowest();

                for (size_t ci = ti; ci < spans.size(); ci += nt) {
                    const ChunkSpan& sp = spans[ci];
                    if (sp.count == 0) continue;

                    const uint8_t* src_ptr = nullptr;
                    if (cloud_or_virtual) {
                        src_ptr = compressed_buf.data() + (sp.file_offset - first_chunk_off);
                    } else {
                        local_comp.resize(static_cast<size_t>(sp.comp_size));
                        local_ifs.seekg(static_cast<std::streamoff>(sp.file_offset), std::ios::beg);
                        local_ifs.read(reinterpret_cast<char*>(local_comp.data()), static_cast<std::streamsize>(sp.comp_size));
                        if (!local_ifs) {
                            wrs[ti].ok = false;
                            wrs[ti].err = "Short read while reading LAZ chunk.";
                            return;
                        }
                        src_ptr = local_comp.data();
                    }

                    size_t pos = 0;
                    const size_t avail = static_cast<size_t>(sp.comp_size);
                    lazperf::InputCb cb = [&](unsigned char* dst, size_t len) {
                        if (pos + len <= avail) {
                            std::memcpy(dst, src_ptr + pos, len);
                            pos += len;
                        } else {
                            size_t copy_n = (pos < avail) ? (avail - pos) : 0;
                            if (copy_n > 0) std::memcpy(dst, src_ptr + pos, copy_n);
                            if (copy_n < len) std::memset(dst + copy_n, 0, len - copy_n);
                            pos = avail;
                        }
                    };

                    auto dec = lazperf::build_las_decompressor(cb, m.point_format, eb_count);
                    if (!dec) {
                        wrs[ti].ok = false;
                        wrs[ti].err = "Failed to build LAZ decompressor for format " + std::to_string(m.point_format);
                        return;
                    }

                    uint8_t* dst_base = m.raw_records.data() + sp.start_pt * rec_len;
                    for (uint64_t k = 0; k < sp.count; ++k) {
                        uint8_t* rec = dst_base + k * rec_len;
                        dec->decompress(reinterpret_cast<char*>(rec));
                        int32_t rx = 0, ry = 0, rz = 0;
                        std::memcpy(&rx, rec + 0, 4);
                        std::memcpy(&ry, rec + 4, 4);
                        std::memcpy(&rz, rec + 8, 4);
                        const double wx = rx * m.sx + m.ox;
                        const double wy = ry * m.sy + m.oy;
                        const double wz = rz * m.sz + m.oz;
                        if (wx < lminx) lminx = wx;
                        if (wy < lminy) lminy = wy;
                        if (wz < lminz) lminz = wz;
                        if (wx > lmaxx) lmaxx = wx;
                        if (wy > lmaxy) lmaxy = wy;
                        if (wz > lmaxz) lmaxz = wz;
                    }
                }

                wrs[ti].min_x = lminx; wrs[ti].max_x = lmaxx;
                wrs[ti].min_y = lminy; wrs[ti].max_y = lmaxy;
                wrs[ti].min_z = lminz; wrs[ti].max_z = lmaxz;
            } catch (const std::exception& e) {
                wrs[ti].ok = false;
                wrs[ti].err = std::string("LAZ decompression error: ") + e.what();
            }
        });
    }
    for (auto& w : workers) w.join();

    // Free compressed buffer immediately before returning
    std::vector<uint8_t>().swap(compressed_buf);

    for (const auto& wr : wrs) {
        if (!wr.ok) {
            err = wr.err;
            return false;
        }
        if (wr.min_x < out_min_x) out_min_x = wr.min_x;
        if (wr.min_y < out_min_y) out_min_y = wr.min_y;
        if (wr.min_z < out_min_z) out_min_z = wr.min_z;
        if (wr.max_x > out_max_x) out_max_x = wr.max_x;
        if (wr.max_y > out_max_y) out_max_y = wr.max_y;
        if (wr.max_z > out_max_z) out_max_z = wr.max_z;
    }

    return true;
}

}  // namespace las2web
