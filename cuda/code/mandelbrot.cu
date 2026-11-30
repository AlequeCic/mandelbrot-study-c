#include "settings.h"

__device__ int calc_pixel(double pos_x, double pos_y, int max_iter) {
    double z_real = 0.0;
    double z_imaginary = 0.0;
    double zr2 = 0.0;
    double zi2 = 0.0;
    int iteration;

    for (iteration = 0; iteration < max_iter; iteration++) {
        double next_z_real = zr2 - zi2 + pos_x;
        z_imaginary = pos_y + 2.0 * z_real * z_imaginary;
        z_real = next_z_real;

        zr2 = z_real * z_real;
        zi2 = z_imaginary * z_imaginary;

        if (zr2 + zi2 > 4.0) {
            break;
        }
    }

    return iteration;
}

__global__ void calc_escape_time_static(int32_t* d_array, int size,
                                        double x_min, double y_min,
                                        double x_step, double y_step,
                                        int max_iter) {
    int px = blockIdx.x * blockDim.x + threadIdx.x;
    int py = blockIdx.y * blockDim.y + threadIdx.y;

    // Ignora threads fora da imagem
    if (px >= size || py >= size) {
        return;
    }

    double pos_x = x_min + px * x_step;
    double pos_y = y_min + py * y_step;
    d_array[(size_t)py * (size_t)size + (size_t)px] = calc_pixel(pos_x, pos_y, max_iter);
}

__global__ void calc_escape_time_dynamic(int32_t* d_array, int size,
                                         double x_min, double y_min,
                                         double x_step, double y_step,
                                         int max_iter, int tiles_x,
                                         int total_tiles, int* d_next_tile) {
    __shared__ int shared_tile;

    while (1) {
        // Primeira thread do bloco pega o proximo tile da fila
        if (threadIdx.x == 0 && threadIdx.y == 0) {
            shared_tile = atomicAdd(d_next_tile, 1);
        }
        __syncthreads();

        int tile = shared_tile;
        if (tile >= total_tiles) {
            break;
        }

        int tile_x = tile % tiles_x;
        int tile_y = tile / tiles_x;
        int px = tile_x * blockDim.x + threadIdx.x;
        int py = tile_y * blockDim.y + threadIdx.y;

        // Ignora threads fora da imagem
        if (px < size && py < size) {
            double pos_x = x_min + px * x_step;
            double pos_y = y_min + py * y_step;
            d_array[(size_t)py * (size_t)size + (size_t)px] = calc_pixel(pos_x, pos_y, max_iter);
        }

        // Espera o bloco terminar antes de sobrescrever shared_tile
        __syncthreads();
    }
}

__device__ void next_batch(int* d_next_pixel, int lane, int* pixel, int* pixel_end) {
    // Junta as threads ativas do warp em um unico atomicAdd
    unsigned mask = __activemask();
    int leader = __ffs(mask) - 1;
    int count = __popc(mask);
    int rank = __popc(mask & ((1u << lane) - 1));
    int base = 0;

    if (lane == leader) {
        base = atomicAdd(d_next_pixel, count * WARP_BATCH);
    }
    base = __shfl_sync(mask, base, leader);

    *pixel = base + rank * WARP_BATCH;
    *pixel_end = *pixel + WARP_BATCH;
}

__global__ void calc_escape_time_warp(int32_t* d_array, int size,
                                      double x_min, double y_min,
                                      double x_step, double y_step,
                                      int max_iter, int total_pixels,
                                      int* d_next_pixel) {
    int tid = threadIdx.y * blockDim.x + threadIdx.x;
    int lane = tid % 32;

    int pixel = 0;
    int pixel_end = 0;
    next_batch(d_next_pixel, lane, &pixel, &pixel_end);

    if (pixel >= total_pixels) {
        return;
    }

    int py = pixel / size;
    int px = pixel % size;
    double pos_x = x_min + px * x_step;
    double pos_y = y_min + py * y_step;
    double z_real = 0.0;
    double z_imaginary = 0.0;
    double zr2 = 0.0;
    double zi2 = 0.0;
    int iteration = 0;

    while (1) {
        double next_z_real = zr2 - zi2 + pos_x;
        z_imaginary = pos_y + 2.0 * z_real * z_imaginary;
        z_real = next_z_real;

        zr2 = z_real * z_real;
        zi2 = z_imaginary * z_imaginary;

        int escaped = (zr2 + zi2 > 4.0);
        if (escaped || iteration + 1 >= max_iter) {
            d_array[(size_t)pixel] = escaped ? iteration : max_iter;

            // Pega o proximo pixel sem esperar as outras threads do warp
            pixel++;
            if (pixel >= pixel_end) {
                next_batch(d_next_pixel, lane, &pixel, &pixel_end);
            }
            if (pixel >= total_pixels) {
                break;
            }

            py = pixel / size;
            px = pixel % size;
            pos_x = x_min + px * x_step;
            pos_y = y_min + py * y_step;
            z_real = 0.0;
            z_imaginary = 0.0;
            zr2 = 0.0;
            zi2 = 0.0;
            iteration = 0;
        } else {
            iteration++;
        }
    }
}

int calc_mandelbrot_cuda(int32_t* array, int size, int is_horse, int strategy,
                         int block_x, int block_y,
                         float* kernel_ms, float* copy_ms) {
    int max_iter = is_horse ? HORSE_MAX_ITER : MAX_ITER;
    double x_min = is_horse ? HORSE_X_MIN : X_MIN;
    double x_max = is_horse ? HORSE_X_MAX : X_MAX;
    double y_min = is_horse ? HORSE_Y_MIN : Y_MIN;
    double y_max = is_horse ? HORSE_Y_MAX : Y_MAX;

    double x_step = (x_max - x_min) / size;
    double y_step = (y_max - y_min) / size;

    // Alocando matriz na GPU
    size_t bytes = (size_t)size * (size_t)size * sizeof(int32_t);
    int32_t* d_array = NULL;
    int* d_next_task = NULL;

    if (cudaMalloc((void**)&d_array, bytes) != cudaSuccess) {
        fprintf(stderr, "Falha de alocacao na GPU\n");
        return 0;
    }

    // Alocando contador atomico para estrategias dinamicas
    if (strategy != STRATEGY_STATIC) {
        if (cudaMalloc((void**)&d_next_task, sizeof(int)) != cudaSuccess) {
            fprintf(stderr, "Falha de alocacao do contador na GPU\n");
            cudaFree(d_array);
            return 0;
        }
        cudaMemset(d_next_task, 0, sizeof(int));
    }

    cudaEvent_t start, stop;
    cudaEventCreate(&start);
    cudaEventCreate(&stop);

    // Configurando blocos e grade
    dim3 dim_block(block_x, block_y);
    dim3 dim_grid((size + block_x - 1) / block_x,
                  (size + block_y - 1) / block_y);

    int tiles_x = (size + block_x - 1) / block_x;
    int tiles_y = (size + block_y - 1) / block_y;
    int total_tiles = tiles_x * tiles_y;
    int total_pixels = size * size;

    int num_blocks = 1;
    if (strategy != STRATEGY_STATIC) {
        int sm_count = 0;
        int blocks_per_sm = 0;
        cudaDeviceGetAttribute(&sm_count, cudaDevAttrMultiProcessorCount, 0);

        if (strategy == STRATEGY_DYNAMIC) {
            cudaOccupancyMaxActiveBlocksPerMultiprocessor(&blocks_per_sm, calc_escape_time_dynamic,
                                                          block_x * block_y, 0);
            num_blocks = sm_count * blocks_per_sm;
            if (num_blocks > total_tiles) num_blocks = total_tiles;
        } else {
            cudaOccupancyMaxActiveBlocksPerMultiprocessor(&blocks_per_sm, calc_escape_time_warp,
                                                          block_x * block_y, 0);
            num_blocks = sm_count * blocks_per_sm;
            if (num_blocks > total_pixels) num_blocks = total_pixels;
        }
        if (num_blocks < 1) num_blocks = 1;
    }

    // Executando e medindo o kernel
    cudaEventRecord(start);

    if (strategy == STRATEGY_STATIC) {
        calc_escape_time_static<<<dim_grid, dim_block>>>(d_array, size, x_min, y_min,
                                                         x_step, y_step, max_iter);
    } else if (strategy == STRATEGY_DYNAMIC) {
        calc_escape_time_dynamic<<<num_blocks, dim_block>>>(d_array, size, x_min, y_min,
                                                            x_step, y_step, max_iter,
                                                            tiles_x, total_tiles, d_next_task);
    } else {
        calc_escape_time_warp<<<num_blocks, dim_block>>>(d_array, size, x_min, y_min,
                                                         x_step, y_step, max_iter,
                                                         total_pixels, d_next_task);
    }

    cudaError_t err = cudaGetLastError();
    if (err != cudaSuccess) {
        fprintf(stderr, "Erro no kernel: %s\n", cudaGetErrorString(err));
        cudaEventDestroy(start);
        cudaEventDestroy(stop);
        cudaFree(d_next_task);
        cudaFree(d_array);
        return 0;
    }
    cudaEventRecord(stop);
    cudaEventSynchronize(stop);
    cudaEventElapsedTime(kernel_ms, start, stop);

    // Copiando resultado da GPU para o host
    cudaEventRecord(start);
    err = cudaMemcpy(array, d_array, bytes, cudaMemcpyDeviceToHost);
    if (err != cudaSuccess) {
        fprintf(stderr, "Erro na copia para o host: %s\n", cudaGetErrorString(err));
        cudaEventDestroy(start);
        cudaEventDestroy(stop);
        cudaFree(d_next_task);
        cudaFree(d_array);
        return 0;
    }
    cudaEventRecord(stop);
    cudaEventSynchronize(stop);
    cudaEventElapsedTime(copy_ms, start, stop);

    // Liberando memoria da GPU
    cudaEventDestroy(start);
    cudaEventDestroy(stop);
    cudaFree(d_next_task);
    cudaFree(d_array);
    return 1;
}
