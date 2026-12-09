cmake_minimum_required(VERSION 3.20)

if(DEFINED KOVA_TARGET AND KOVA_TARGET STREQUAL "macos-arm64")
  set(CMAKE_OSX_DEPLOYMENT_TARGET "13.0" CACHE STRING "Minimum macOS version" FORCE)
endif()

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
set(ZLIB_ROOT "${KOVA_SDK_DIR}" CACHE PATH "Static zlib in the relocatable SDK")
set(zstd_DIR "${KOVA_SDK_DIR}/lib/cmake/zstd" CACHE PATH "Static zstd in the relocatable SDK")
if(KOVA_TARGET STREQUAL "windows-x86_64")
  set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded")
  set(KOVA_VCPKG_DIR "${KOVA_SDK_DIR}/vcpkg-installed/x64-windows-static")
  list(PREPEND CMAKE_PREFIX_PATH "${KOVA_VCPKG_DIR}")
  set(ZLIB_ROOT "${KOVA_VCPKG_DIR}" CACHE PATH "Static zlib in the relocatable SDK" FORCE)

  # LLVMConfig.cmake clears ZLIB_ROOT before it calls find_package(ZLIB).
  find_library(KOVA_ZLIB_STATIC NAMES zlib.lib libzs.lib zs.lib zlibstatic.lib
    PATHS "${KOVA_VCPKG_DIR}/lib" NO_DEFAULT_PATH)
  set(ZLIB_LIBRARY "${KOVA_ZLIB_STATIC}" CACHE FILEPATH "" FORCE)
  set(ZLIB_INCLUDE_DIR "${KOVA_VCPKG_DIR}/include" CACHE PATH "" FORCE)

  if(IS_DIRECTORY "${KOVA_VCPKG_DIR}/share/zstd")
    set(zstd_DIR "${KOVA_VCPKG_DIR}/share/zstd" CACHE PATH "" FORCE)
  endif()

  # LLVMConfig.cmake probes zstd with MODULE mode, which can bypass vcpkg's
  # CONFIG target. Load the CONFIG package before LLVMExports references it.
  if(EXISTS "${KOVA_VCPKG_DIR}/share/zstd/zstdConfig.cmake")
    find_package(zstd CONFIG REQUIRED
      PATHS "${KOVA_VCPKG_DIR}/share/zstd"
      NO_DEFAULT_PATH)
  endif()
  if(NOT TARGET zstd::libzstd_static)
    find_library(KOVA_ZSTD_STATIC NAMES zstd.lib zstd_static.lib
      PATHS "${KOVA_VCPKG_DIR}/lib" NO_DEFAULT_PATH)
    if(NOT KOVA_ZSTD_STATIC)
      message(FATAL_ERROR "static zstd not found under ${KOVA_VCPKG_DIR}/lib")
    endif()
    add_library(zstd::libzstd_static STATIC IMPORTED GLOBAL)
    set_target_properties(zstd::libzstd_static PROPERTIES
      IMPORTED_LOCATION "${KOVA_ZSTD_STATIC}")
  endif()

  find_library(KOVA_LIBXML2_STATIC NAMES libxml2.lib libxml2s.lib
    PATHS "${KOVA_VCPKG_DIR}/lib" NO_DEFAULT_PATH)
  set(LIBXML2_LIBRARY "${KOVA_LIBXML2_STATIC}" CACHE FILEPATH "" FORCE)
  if(IS_DIRECTORY "${KOVA_VCPKG_DIR}/include/libxml2")
    set(LIBXML2_INCLUDE_DIR "${KOVA_VCPKG_DIR}/include/libxml2" CACHE PATH "" FORCE)
  else()
    set(LIBXML2_INCLUDE_DIR "${KOVA_VCPKG_DIR}/include" CACHE PATH "" FORCE)
  endif()
endif()

find_package(LLVM REQUIRED CONFIG)
find_package(LLD REQUIRED CONFIG)
message(STATUS "Relocation smoke LLVM ${LLVM_PACKAGE_VERSION} at ${LLVM_DIR}")
message(STATUS "Relocation smoke LLD at ${LLD_DIR}")

set(KOVA_LINK_LIBS LLVMCore LLVMSupport)
if(KOVA_TARGET STREQUAL "linux-x86_64" OR KOVA_TARGET STREQUAL "linux-aarch64")
  set(KOVA_NATIVE_LLD lldELF)
  set(KOVA_NATIVE_LLD_ARCHIVE liblldELF.a)
elseif(KOVA_TARGET STREQUAL "macos-arm64")
  set(KOVA_NATIVE_LLD lldMachO)
  set(KOVA_NATIVE_LLD_ARCHIVE liblldMachO.a)
elseif(KOVA_TARGET STREQUAL "windows-x86_64")
  set(KOVA_NATIVE_LLD lldCOFF)
  set(KOVA_NATIVE_LLD_ARCHIVE lldCOFF.lib)
endif()

if(NOT KOVA_TARGET STREQUAL "windows-x86_64")
  find_library(KOVA_ZLIB_STATIC NAMES libz.a zlib.lib zs.lib zlibstatic.lib
    PATHS "${KOVA_SDK_DIR}/lib" "${KOVA_SDK_DIR}/vcpkg-installed/x64-windows-static/lib"
    NO_DEFAULT_PATH)
endif()
if(KOVA_TARGET STREQUAL "linux-x86_64" OR KOVA_TARGET STREQUAL "linux-aarch64")
  find_library(KOVA_ZSTD_STATIC NAMES libzstd.a zstd_static.lib
    PATHS "${KOVA_SDK_DIR}/lib" NO_DEFAULT_PATH)
else()
  find_library(KOVA_ZSTD_STATIC NAMES libzstd.a zstd.lib zstd_static.lib
    PATHS "${KOVA_SDK_DIR}/lib" "${KOVA_SDK_DIR}/vcpkg-installed/x64-windows-static/lib"
    NO_DEFAULT_PATH)
endif()
if(NOT KOVA_ZLIB_STATIC OR NOT KOVA_ZSTD_STATIC)
  message(FATAL_ERROR "static zlib/zstd not found under ${KOVA_SDK_DIR}")
endif()

foreach(required_target IN ITEMS LLVMCore LLVMSupport lldCommon lldWasm)
  if(NOT TARGET ${required_target})
    message(FATAL_ERROR "required static target ${required_target} was not exported by this SDK")
  endif()
endforeach()
foreach(required_target IN ITEMS ${KOVA_NATIVE_LLD})
  if(NOT TARGET ${required_target})
    message(FATAL_ERROR "required static target ${required_target} was not exported by this SDK")
  endif()
endforeach()
list(APPEND KOVA_LINK_LIBS lldCommon ${KOVA_NATIVE_LLD} lldWasm)

add_executable(kova_relocation_smoke main.cpp)
target_include_directories(kova_relocation_smoke BEFORE PRIVATE "${KOVA_SDK_DIR}/include")
target_include_directories(kova_relocation_smoke PRIVATE ${LLVM_INCLUDE_DIRS} ${LLD_INCLUDE_DIRS})
target_compile_definitions(kova_relocation_smoke PRIVATE ${LLVM_DEFINITIONS})
target_compile_features(kova_relocation_smoke PRIVATE cxx_std_17)
target_link_libraries(kova_relocation_smoke PRIVATE
  ${KOVA_LINK_LIBS} ${KOVA_ZLIB_STATIC} ${KOVA_ZSTD_STATIC})
if(KOVA_TARGET STREQUAL "windows-x86_64")
  target_link_libraries(kova_relocation_smoke PRIVATE
    "${KOVA_SDK_DIR}/lib/ssl.lib" "${KOVA_SDK_DIR}/lib/crypto.lib" ws2_32)
else()
  target_link_libraries(kova_relocation_smoke PRIVATE
    "${KOVA_SDK_DIR}/lib/libssl.a" "${KOVA_SDK_DIR}/lib/libcrypto.a")
endif()

if(KOVA_TARGET STREQUAL "linux-x86_64" OR KOVA_TARGET STREQUAL "linux-aarch64")
  set(KOVA_MUSL_SYSROOT "${KOVA_SDK_DIR}/sysroot")
  if(KOVA_TARGET STREQUAL "linux-x86_64")
    set(KOVA_MUSL_TARGET "x86_64-unknown-linux-musl")
  else()
    set(KOVA_MUSL_TARGET "aarch64-unknown-linux-musl")
  endif()
  target_compile_options(kova_relocation_smoke PRIVATE
    "--target=${KOVA_MUSL_TARGET}" "--sysroot=${KOVA_MUSL_SYSROOT}")
  target_include_directories(kova_relocation_smoke SYSTEM BEFORE PRIVATE
    "${KOVA_SDK_DIR}/include/c++/v1")
  target_compile_options(kova_relocation_smoke PRIVATE
    "$<$<COMPILE_LANGUAGE:CXX>:-nostdinc++>" -D_LIBCPP_HAS_MUSL_LIBC=1)
  target_link_options(kova_relocation_smoke PRIVATE
    "--target=${KOVA_MUSL_TARGET}" "--sysroot=${KOVA_MUSL_SYSROOT}"
    "-fuse-ld=lld" "--rtlib=compiler-rt" "--unwindlib=none"
    "-nostdlib++" "-static" "-no-pie" "-Wl,-z,stack-size=8388608"
    "-L${KOVA_MUSL_SYSROOT}/lib" "-L${KOVA_SDK_DIR}/lib")
  target_link_libraries(kova_relocation_smoke PRIVATE
    "${KOVA_SDK_DIR}/lib/libc++.a" "${KOVA_SDK_DIR}/lib/libc++abi.a"
    "${KOVA_SDK_DIR}/lib/libunwind.a" "${KOVA_ZLIB_STATIC}")
elseif(KOVA_TARGET STREQUAL "macos-arm64")
  target_include_directories(kova_relocation_smoke SYSTEM BEFORE PRIVATE
    "${KOVA_SDK_DIR}/include/c++/v1")
  target_compile_options(kova_relocation_smoke PRIVATE
    "$<$<COMPILE_LANGUAGE:CXX>:-nostdinc++>")
  target_link_options(kova_relocation_smoke PRIVATE "-nostdlib++")
  target_link_libraries(kova_relocation_smoke PRIVATE
    "${KOVA_SDK_DIR}/lib/libc++.a" "${KOVA_SDK_DIR}/lib/libc++abi.a")
elseif(KOVA_TARGET STREQUAL "windows-x86_64")
  foreach(archive IN ITEMS iconv.lib charset.lib)
    if(EXISTS "${KOVA_VCPKG_DIR}/lib/${archive}")
      target_link_libraries(kova_relocation_smoke PRIVATE "${KOVA_VCPKG_DIR}/lib/${archive}")
    endif()
  endforeach()
endif()
