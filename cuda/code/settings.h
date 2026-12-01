#ifndef SETTINGS_H
#define SETTINGS_H

#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <cuda_runtime.h>

static_assert(sizeof(int32_t) == 4, "The canonical output requires 32-bit integers.");

// Problem variables
#define MAX_ROWS 4096
#define MAX_COLUMNS 4096
#define MAX_ITER 1000
#define X_MAX 1.0
#define X_MIN -2.0
#define Y_MAX 1.5
#define Y_MIN -1.5

#define HORSE_MAX_ITER 5000
#define HORSE_X_MAX (-0.743643887 + 1.5e-3)
#define HORSE_X_MIN (-0.743643887 - 1.5e-3)
#define HORSE_Y_MAX (0.131825904 + 1.5e-3)
#define HORSE_Y_MIN (0.131825904 - 1.5e-3)

#define BLOCK_X 16
#define BLOCK_Y 16
#define WARP_BATCH 8

// Execution strategies
#define STRATEGY_STATIC 0
#define STRATEGY_DYNAMIC 1
#define STRATEGY_WARP 2

// Output directories
#define OUTPUT_ESCAPE_BIN "output_binaries"
#define OUTPUT_IMAGES_BIN "output_images"

//output names
#define CUDA_ESCAPE_FILE_NAME "cuda_output.bin"
#define HORSE_CUDA_ESCAPE_FILE_NAME "horse_cuda_output.bin"

// settings functions (files and memory allocation)
int array_alloc(int32_t** array, int rows, int columns);
int read_output(int32_t* array, size_t count, const char* file_name);
int write_output(const int32_t* array, size_t count, const char* file_name);

struct BenchmarkOptions {
    const char* case_name;
    const char* strategy_name;
    const char* output_file;
    int strategy;
    int size;
    int block_x;
    int block_y;
    int warmup;
    int repetitions;
    int workers;
    bool measure_fbc;
};

bool print_cuda_device_info();
bool run_mandelbrot_cuda(const BenchmarkOptions& options);

#endif
