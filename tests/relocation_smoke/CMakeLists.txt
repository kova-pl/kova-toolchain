cmake_minimum_required(VERSION 3.20)
project(kova_relocation_smoke LANGUAGES C CXX)

if(NOT DEFINED KOVA_SDK_DIR)
  message(FATAL_ERROR "KOVA_SDK_DIR is required")
endif()
if(NOT DEFINED KOVA_TARGET)
  message(FATAL_ERROR "KOVA_TARGET is required")
endif()
if(NOT DEFINED CMAKE_CXX_STANDARD)
  set(CMAKE_CXX_STANDARD 17)
endif()

set(CMAKE_PREFIX_PATH "${KOVA_SDK_DIR}" ${CMAKE_PREFIX_PATH})
if(KOVA_TARGET STREQUAL "windows-x86_64")
  set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded")
endif()

find_package(LLVM REQUIRED CONFIG)
find_package(LLD REQUIRED CONFIG)
message(STATUS "Relocation smoke LLVM ${LLVM_PACKAGE_VERSION} at ${LLVM_DIR}")
message(STATUS "Relocation smoke LLD at ${LLD_DIR}")

set(KOVA_LINK_LIBS LLVMCore LLVMSupport lldCommon)
if(KOVA_TARGET STREQUAL "linux-x86_64" OR KOVA_TARGET STREQUAL "linux-aarch64")
  list(APPEND KOVA_LINK_LIBS lldELF)
elseif(KOVA_TARGET STREQUAL "macos-arm64")
  list(APPEND KOVA_LINK_LIBS lldMachO)
elseif(KOVA_TARGET STREQUAL "windows-x86_64")
  list(APPEND KOVA_LINK_LIBS lldCOFF)
endif()
list(APPEND KOVA_LINK_LIBS lldWasm)

find_library(KOVA_ZLIB_STATIC NAMES libz.a zlib.lib zlibstatic.lib zlibstaticd.lib
  PATHS "${KOVA_SDK_DIR}/lib" "${KOVA_SDK_DIR}/vcpkg-installed/x64-windows-static/lib"
  NO_DEFAULT_PATH)
find_library(KOVA_ZSTD_STATIC NAMES libzstd.a zstd.lib zstd_static.lib
  PATHS "${KOVA_SDK_DIR}/lib" "${KOVA_SDK_DIR}/vcpkg-installed/x64-windows-static/lib"
  NO_DEFAULT_PATH)
if(NOT KOVA_ZLIB_STATIC OR NOT KOVA_ZSTD_STATIC)
  message(FATAL_ERROR "static zlib/zstd not found under ${KOVA_SDK_DIR}")
endif()

foreach(required_target IN ITEMS LLVMCore LLVMSupport lldCommon lldWasm)
  if(NOT TARGET ${required_target})
    message(FATAL_ERROR "required static target ${required_target} was not exported by this SDK")
  endif()
endforeach()

add_executable(kova_relocation_smoke main.cpp)
target_include_directories(kova_relocation_smoke PRIVATE ${LLVM_INCLUDE_DIRS} ${LLD_INCLUDE_DIRS})
target_compile_definitions(kova_relocation_smoke PRIVATE ${LLVM_DEFINITIONS})
target_compile_features(kova_relocation_smoke PRIVATE cxx_std_17)
target_link_libraries(kova_relocation_smoke PRIVATE
  ${KOVA_LINK_LIBS} ${KOVA_ZLIB_STATIC} ${KOVA_ZSTD_STATIC})

if(KOVA_TARGET STREQUAL "linux-x86_64" OR KOVA_TARGET STREQUAL "linux-aarch64")
  set(KOVA_MUSL_SYSROOT "${KOVA_SDK_DIR}/sysroot")
  target_compile_options(kova_relocation_smoke PRIVATE
    "-isystem${KOVA_SDK_DIR}/include/c++/v1" -D_LIBCPP_HAS_MUSL_LIBC=1)
  target_link_options(kova_relocation_smoke PRIVATE
    "-nostdlib++" "-static" "-Wl,-z,stack-size=8388608"
    "-L${KOVA_MUSL_SYSROOT}/lib" "-L${KOVA_SDK_DIR}/lib")
  target_link_libraries(kova_relocation_smoke PRIVATE
    "${KOVA_SDK_DIR}/lib/libc++.a" "${KOVA_SDK_DIR}/lib/libc++abi.a"
    "${KOVA_SDK_DIR}/lib/libunwind.a" "${KOVA_SDK_DIR}/lib/libssl.a"
    "${KOVA_SDK_DIR}/lib/libcrypto.a" "${KOVA_ZLIB_STATIC}")
elseif(KOVA_TARGET STREQUAL "macos-arm64")
  set(CMAKE_OSX_DEPLOYMENT_TARGET "13.0")
  target_compile_options(kova_relocation_smoke PRIVATE "-nostdinc++")
  target_include_directories(kova_relocation_smoke PRIVATE "${KOVA_SDK_DIR}/include/c++/v1")
  target_link_options(kova_relocation_smoke PRIVATE "-nostdlib++")
  target_link_libraries(kova_relocation_smoke PRIVATE
    "${KOVA_SDK_DIR}/lib/libc++.a" "${KOVA_SDK_DIR}/lib/libc++abi.a")
endif()
