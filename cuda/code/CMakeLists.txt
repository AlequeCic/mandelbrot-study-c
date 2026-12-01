cmake_minimum_required(VERSION 3.24)
if(NOT DEFINED CMAKE_BUILD_TYPE AND NOT DEFINED ENV{CMAKE_BUILD_TYPE})
    set(mandelbrot_default_build_type ON)
endif()
project(mandelbrot_cuda LANGUAGES C)

option(MANDELBROT_BUILD_CUDA "Build the CUDA executable" ON)
option(MANDELBROT_CUDA_FMA "Allow floating-point contraction in CUDA kernels" OFF)

if(NOT CMAKE_CONFIGURATION_TYPES AND mandelbrot_default_build_type)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

# Build the canonical reference on the GPU host without requiring MPI or OpenMP.
set(serial_source_dir "${CMAKE_CURRENT_SOURCE_DIR}/../../mpi/code")
add_executable(serial_reference
    "${serial_source_dir}/serial_reference.c"
    "${serial_source_dir}/mandelbrot.c"
    "${serial_source_dir}/settings.c")
set_target_properties(serial_reference PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES)
if(MSVC)
    set(serial_fp_flag /fp:strict)
elseif(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
    set(serial_fp_flag -ffp-contract=off)
endif()
if(serial_fp_flag)
    target_compile_options(serial_reference PRIVATE "${serial_fp_flag}")
endif()

if(MANDELBROT_BUILD_CUDA)
    enable_language(CUDA)
    if(NOT CMAKE_CUDA_COMPILER_ID STREQUAL "NVIDIA")
        message(FATAL_ERROR "The CUDA target uses NVIDIA nvcc")
    endif()

    add_executable(mandelbrot_cuda main.cu mandelbrot.cu settings.cu)
    set_target_properties(mandelbrot_cuda PROPERTIES CUDA_STANDARD 14 CUDA_STANDARD_REQUIRED YES)
    if(MANDELBROT_CUDA_FMA)
        set(cuda_fma true)
    else()
        set(cuda_fma false)
    endif()
    target_compile_options(mandelbrot_cuda PRIVATE
        "$<$<CONFIG:Release>:-O3>" --generate-line-info "--fmad=${cuda_fma}")

    string(CONCAT benchmark_build_info
        "configuration=$<CONFIG>\n"
        "cuda_compiler=${CMAKE_CUDA_COMPILER_ID} ${CMAKE_CUDA_COMPILER_VERSION}\n"
        "cuda_architectures=$<TARGET_PROPERTY:mandelbrot_cuda,CUDA_ARCHITECTURES>\n"
        "cuda_flags=$<IF:$<CONFIG:Release>,-O3 ,>--generate-line-info --fmad=${cuda_fma}\n"
        "cuda_flags_global=${CMAKE_CUDA_FLAGS}\n"
        "cuda_flags_release=${CMAKE_CUDA_FLAGS_RELEASE}\n"
        "serial_compiler=${CMAKE_C_COMPILER_ID} ${CMAKE_C_COMPILER_VERSION}\n"
        "serial_flags=${serial_fp_flag}\n"
        "serial_flags_global=${CMAKE_C_FLAGS}\n"
        "serial_flags_release=${CMAKE_C_FLAGS_RELEASE}\n")
    file(GENERATE OUTPUT "$<TARGET_FILE_DIR:mandelbrot_cuda>/cuda_build.txt"
        CONTENT "${benchmark_build_info}" TARGET mandelbrot_cuda)
endif()
