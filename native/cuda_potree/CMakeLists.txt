cmake_minimum_required(VERSION 3.24)

# Must be set BEFORE project() so CMake does not auto-pick a legacy default (sm_75).
# Ampere (86), Ada incl. RTX 4090 / RTX 6000 Ada (89), Hopper (90),
# Blackwell data-center (100) & consumer / RTX PRO Blackwell (120), plus PTX for forward compatibility.
if(NOT DEFINED CMAKE_CUDA_ARCHITECTURES)
    set(CMAKE_CUDA_ARCHITECTURES "86-real;89-real;90-real;100-real;120-real;120-virtual")
endif()

if(POLICY CMP0177)
    cmake_policy(SET CMP0177 NEW)
endif()
if(POLICY CMP0135)
    cmake_policy(SET CMP0135 NEW)
endif()

project(Las2WebCudaConverter LANGUAGES CXX CUDA)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CUDA_STANDARD 20)
set(CMAKE_CUDA_STANDARD_REQUIRED ON)

# Statically link CUDA runtime so portable distribution requires only the NVIDIA display driver.
set(CMAKE_CUDA_RUNTIME_LIBRARY Static)

# Fetch HobuInc/laz-perf 3.4.0 (Apache-2.0) for LAZ decoding & COPC 1.0 writing.
# Compiled directly as a clean static target with LAZPERF_VENDORED (no DLLs, no tests/tools).
if(NOT DEFINED LAZPERF_SRC_DIR OR NOT EXISTS "${LAZPERF_SRC_DIR}/cpp/lazperf/lazperf.cpp")
    include(FetchContent)
    if(POLICY CMP0169)
        cmake_policy(SET CMP0169 OLD)
    endif()
    FetchContent_Declare(
        lazperf_dl
        URL https://github.com/HobuInc/laz-perf/archive/refs/tags/3.4.0.tar.gz
        DOWNLOAD_EXTRACT_TIMESTAMP TRUE
    )
    FetchContent_GetProperties(lazperf_dl)
    if(NOT lazperf_dl_POPULATED)
        FetchContent_Populate(lazperf_dl)
    endif()
    set(LAZPERF_SRC_DIR "${lazperf_dl_SOURCE_DIR}")
endif()

file(GLOB LAZPERF_SRCS
    "${LAZPERF_SRC_DIR}/cpp/lazperf/*.cpp"
    "${LAZPERF_SRC_DIR}/cpp/lazperf/detail/*.cpp"
)

add_library(lazperf_s STATIC ${LAZPERF_SRCS})
target_include_directories(lazperf_s PUBLIC "${LAZPERF_SRC_DIR}/cpp")
target_compile_definitions(lazperf_s PUBLIC LAZPERF_VENDORED)
set_target_properties(lazperf_s PROPERTIES CXX_STANDARD 17 CXX_STANDARD_REQUIRED ON)

if(MSVC)
    target_compile_options(lazperf_s PRIVATE /O2 /W0 /utf-8 /EHsc)
else()
    target_compile_options(lazperf_s PRIVATE -O3 -w)
endif()

add_executable(Las2WebCudaConverter
    src/main.cpp
    src/gpu_octree.cu
    src/cpu_octree.cpp
    src/laz_io.cpp
    src/copc_writer.cpp
)

target_include_directories(Las2WebCudaConverter PRIVATE src)
target_link_libraries(Las2WebCudaConverter PRIVATE lazperf_s)

if(MSVC)
    target_compile_options(Las2WebCudaConverter PRIVATE
        $<$<COMPILE_LANGUAGE:CXX>:/O2 /W4 /utf-8 /Zc:preprocessor /EHsc>
        $<$<COMPILE_LANGUAGE:CUDA>:-O3 --use_fast_math -Xcompiler=/utf-8 -Xcompiler=/Zc:preprocessor>
    )
else()
    target_compile_options(Las2WebCudaConverter PRIVATE
        $<$<COMPILE_LANGUAGE:CXX>:-O3 -Wall -Wextra>
        $<$<COMPILE_LANGUAGE:CUDA>:-O3 --use_fast_math>
    )
endif()

# Deploy directly into Las2Web/bin/Las2WebCudaConverter on install
install(TARGETS Las2WebCudaConverter
    RUNTIME DESTINATION "${CMAKE_SOURCE_DIR}/../../bin/Las2WebCudaConverter"
)
