#include "settings.h"

#include <algorithm>
#include <chrono>
#include <memory>

using TaskIndex = unsigned long long;
using CycleCount = unsigned long long;
using WallClock = std::chrono::steady_clock;

struct Region {
    double x_min;
    double y_min;
    double x_step;
    double y_step;
    int max_iter;
};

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

__device__ bool is_block_leader() {
    return threadIdx.x == 0 && threadIdx.y == 0;
}

__device__ TaskIndex linear_block_index() {
    return (TaskIndex)blockIdx.y * gridDim.x + blockIdx.x;
}

__device__ void start_block_timer(CycleCount* start) {
    if (is_block_leader()) {
        *start = clock64();
    }
    __syncthreads();
}

__device__ void stop_block_timer(CycleCount* samples, CycleCount start, bool did_work) {
    int active = __syncthreads_or(did_work);
    if (is_block_leader()) {
        // Entrada zero identifica um bloco que nao processou pixels.
        samples[linear_block_index()] = active ? clock64() - start : 0;
    }
}

__device__ bool calc_tile_pixel(int32_t* array, unsigned size, Region region,
                                unsigned tile_x, unsigned tile_y) {
    unsigned px = tile_x * blockDim.x + threadIdx.x;
    unsigned py = tile_y * blockDim.y + threadIdx.y;
    if (px >= size || py >= size) {
        return false;
    }

    double pos_x = region.x_min + px * region.x_step;
    double pos_y = region.y_min + py * region.y_step;
    array[(size_t)py * size + px] = calc_pixel(pos_x, pos_y, region.max_iter);
    return true;
}

template <bool Measure, bool GridStride>
__global__ void calc_escape_time_static(int32_t* array, unsigned size, Region region,
                                         unsigned tiles_x, TaskIndex total_tiles,
                                         CycleCount* samples) {
    __shared__ CycleCount start;
    if (Measure) {
        start_block_timer(&start);
    }

    bool did_work = false;
    if (GridStride) {
        for (TaskIndex tile = blockIdx.x; tile < total_tiles; tile += gridDim.x) {
            did_work |= calc_tile_pixel(array, size, region, (unsigned)(tile % tiles_x),
                                        (unsigned)(tile / tiles_x));
        }
    } else {
        did_work = calc_tile_pixel(array, size, region, blockIdx.x, blockIdx.y);
    }

    if (Measure) {
        stop_block_timer(samples, start, did_work);
    }
}

template <bool Measure>
__global__ void calc_escape_time_dynamic(int32_t* array, unsigned size, Region region,
                                          unsigned tiles_x, TaskIndex total_tiles,
                                          TaskIndex* next_tile, CycleCount* samples) {
    __shared__ CycleCount start;
    __shared__ TaskIndex shared_tile;
    if (Measure) {
        start_block_timer(&start);
    }

    bool did_work = false;
    while (true) {
        if (is_block_leader()) {
            shared_tile = atomicAdd(next_tile, 1ULL);
        }
        __syncthreads();

        TaskIndex tile = shared_tile;
        if (tile >= total_tiles) {
            break;
        }

        did_work |= calc_tile_pixel(array, size, region, (unsigned)(tile % tiles_x),
                                    (unsigned)(tile / tiles_x));
        __syncthreads();
    }

    if (Measure) {
        stop_block_timer(samples, start, did_work);
    }
}

__device__ void next_batch(TaskIndex* next_pixel, int lane, TaskIndex* pixel, TaskIndex* end) {
    unsigned mask = __activemask();
    int leader = __ffs(mask) - 1;
    int count = __popc(mask);
    int rank = __popc(mask & ((1u << lane) - 1));
    TaskIndex base = 0;

    if (lane == leader) {
        base = atomicAdd(next_pixel, (TaskIndex)count * WARP_BATCH);
    }
    base = __shfl_sync(mask, base, leader);
    *pixel = base + rank * WARP_BATCH;
    *end = *pixel + WARP_BATCH;
}

template <bool Measure>
__global__ void calc_escape_time_warp(int32_t* array, unsigned size, Region region,
                                       TaskIndex total_pixels, TaskIndex* next_pixel,
                                       CycleCount* samples) {
    __shared__ CycleCount start;
    if (Measure) {
        start_block_timer(&start);
    }

    int lane = (threadIdx.y * blockDim.x + threadIdx.x) % warpSize;
    TaskIndex pixel = 0;
    TaskIndex end = 0;
    next_batch(next_pixel, lane, &pixel, &end);
    bool did_work = pixel < total_pixels;

    if (did_work) {
        double pos_x = region.x_min + (unsigned)(pixel % size) * region.x_step;
        double pos_y = region.y_min + (unsigned)(pixel / size) * region.y_step;
        double z_real = 0.0;
        double z_imaginary = 0.0;
        double zr2 = 0.0;
        double zi2 = 0.0;
        int iteration = 0;

        while (true) {
            double next_z_real = zr2 - zi2 + pos_x;
            z_imaginary = pos_y + 2.0 * z_real * z_imaginary;
            z_real = next_z_real;

            zr2 = z_real * z_real;
            zi2 = z_imaginary * z_imaginary;
            bool escaped = zr2 + zi2 > 4.0;
            if (escaped || iteration + 1 >= region.max_iter) {
                array[(size_t)pixel] = escaped ? iteration : region.max_iter;

                // Cada lane pega o proximo pixel do seu lote ao terminar.
                pixel++;
                if (pixel >= end) {
                    next_batch(next_pixel, lane, &pixel, &end);
                }
                if (pixel >= total_pixels) {
                    break;
                }

                pos_x = region.x_min + (unsigned)(pixel % size) * region.x_step;
                pos_y = region.y_min + (unsigned)(pixel / size) * region.y_step;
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

    if (Measure) {
        stop_block_timer(samples, start, did_work);
    }
}

static bool check_cuda(cudaError_t error, const char* operation) {
    if (error == cudaSuccess) {
        return true;
    }
    fprintf(stderr, "%s: %s\n", operation, cudaGetErrorString(error));
    return false;
}

static bool get_device_properties(cudaDeviceProp* properties) {
    int device;
    return check_cuda(cudaGetDevice(&device), "cudaGetDevice") &&
           check_cuda(cudaGetDeviceProperties(properties, device), "cudaGetDeviceProperties");
}

template <bool Measure>
static bool get_kernel_max_threads(int strategy, bool stride, int* maximum) {
    cudaFuncAttributes attributes;
    cudaError_t status;
    if (strategy == STRATEGY_STATIC && stride) {
        status = cudaFuncGetAttributes(&attributes, calc_escape_time_static<Measure, true>);
    } else if (strategy == STRATEGY_STATIC) {
        status = cudaFuncGetAttributes(&attributes, calc_escape_time_static<Measure, false>);
    } else if (strategy == STRATEGY_DYNAMIC) {
        status = cudaFuncGetAttributes(&attributes, calc_escape_time_dynamic<Measure>);
    } else {
        status = cudaFuncGetAttributes(&attributes, calc_escape_time_warp<Measure>);
    }
    if (!check_cuda(status, "cudaFuncGetAttributes")) {
        return false;
    }
    *maximum = attributes.maxThreadsPerBlock;
    return true;
}

struct KernelLimits {
    int fixed;
    int fixed_workers;
    int dynamic;
    int warp;
};

template <bool Measure>
static bool get_kernel_limits(KernelLimits* limits) {
    return get_kernel_max_threads<Measure>(STRATEGY_STATIC, false, &limits->fixed) &&
           get_kernel_max_threads<Measure>(STRATEGY_STATIC, true, &limits->fixed_workers) &&
           get_kernel_max_threads<Measure>(STRATEGY_DYNAMIC, false, &limits->dynamic) &&
           get_kernel_max_threads<Measure>(STRATEGY_WARP, false, &limits->warp);
}

static void print_kernel_limits(const char* key, const KernelLimits& limits) {
    printf(",\"%s\":{\"static\":%d,\"static_workers\":%d,\"dynamic\":%d,\"warp\":%d}",
           key, limits.fixed, limits.fixed_workers, limits.dynamic, limits.warp);
}

static void print_json_string(const char* string) {
    putchar('"');
    for (const unsigned char* character = (const unsigned char*)string; *character; character++) {
        if (*character < 32) {
            printf("\\u%04x", (unsigned)*character);
        } else {
            if (*character == '"' || *character == '\\') {
                putchar('\\');
            }
            putchar(*character);
        }
    }
    putchar('"');
}

bool print_cuda_device_info() {
    cudaDeviceProp properties;
    size_t free_memory;
    size_t total_memory;
    int driver_version;
    int runtime_version;
    KernelLimits timing_limits;
    KernelLimits fbc_limits;
    if (!get_device_properties(&properties) ||
        !check_cuda(cudaMemGetInfo(&free_memory, &total_memory), "cudaMemGetInfo") ||
        !check_cuda(cudaDriverGetVersion(&driver_version), "cudaDriverGetVersion") ||
        !check_cuda(cudaRuntimeGetVersion(&runtime_version), "cudaRuntimeGetVersion") ||
        !get_kernel_limits<false>(&timing_limits) || !get_kernel_limits<true>(&fbc_limits)) {
        return false;
    }

    printf("cuda_device {\"name\":");
    print_json_string(properties.name);
    printf(",\"sm_count\":%d,\"compute_capability\":\"%d.%d\","
           "\"total_memory_bytes\":%zu,\"free_memory_bytes\":%zu,"
           "\"max_threads_per_block\":%d,\"max_block_x\":%d,\"max_block_y\":%d,"
           "\"max_grid_x\":%d,\"max_grid_y\":%d,\"driver_version\":%d,"
           "\"runtime_version\":%d,\"warp_size\":%d",
           properties.multiProcessorCount, properties.major, properties.minor,
           total_memory, free_memory, properties.maxThreadsPerBlock,
           properties.maxThreadsDim[0], properties.maxThreadsDim[1],
           properties.maxGridSize[0], properties.maxGridSize[1],
           driver_version, runtime_version, properties.warpSize);
    print_kernel_limits("kernel_max_threads_per_block", timing_limits);
    print_kernel_limits("fbc_kernel_max_threads_per_block", fbc_limits);
    printf("}\n");
    return true;
}

template <typename T>
struct DeviceBuffer {
    T* data = nullptr;

    ~DeviceBuffer() {
        if (data) {
            cudaFree(data);
        }
    }

    bool allocate(size_t count, const char* operation) {
        return check_cuda(cudaMalloc((void**)&data, count * sizeof(T)), operation);
    }
};

struct CudaEvents {
    cudaEvent_t start = nullptr;
    cudaEvent_t stop = nullptr;

    ~CudaEvents() {
        if (start) {
            cudaEventDestroy(start);
        }
        if (stop) {
            cudaEventDestroy(stop);
        }
    }

    bool create() {
        return check_cuda(cudaEventCreate(&start), "cudaEventCreate(start)") &&
               check_cuda(cudaEventCreate(&stop), "cudaEventCreate(stop)");
    }

    bool kernel_time(float* milliseconds) const {
        return check_cuda(cudaEventRecord(stop), "cudaEventRecord(stop)") &&
               check_cuda(cudaEventSynchronize(stop), "cudaEventSynchronize(stop)") &&
               check_cuda(cudaEventElapsedTime(milliseconds, start, stop), "cudaEventElapsedTime");
    }
};

struct LaunchGeometry {
    dim3 block;
    dim3 grid;
    unsigned tiles_x;
    TaskIndex total_tiles;
    bool static_grid_stride;
};

static bool configure_launch(const BenchmarkOptions& options, const cudaDeviceProp& properties,
                              LaunchGeometry* launch) {
    if (options.block_x > properties.maxThreadsDim[0] ||
        options.block_y > properties.maxThreadsDim[1] ||
        options.block_x > properties.maxThreadsPerBlock / options.block_y) {
        fprintf(stderr, "Bloco %dx%d excede os limites de %s\n",
                options.block_x, options.block_y, properties.name);
        return false;
    }

    launch->block = dim3(options.block_x, options.block_y);
    launch->tiles_x = (options.size - 1) / options.block_x + 1;
    unsigned tiles_y = (options.size - 1) / options.block_y + 1;
    launch->total_tiles = (TaskIndex)launch->tiles_x * tiles_y;
    launch->static_grid_stride = options.workers > 0;
    int kernel_limit;
    bool queried = options.measure_fbc ?
        get_kernel_max_threads<true>(options.strategy, launch->static_grid_stride, &kernel_limit) :
        get_kernel_max_threads<false>(options.strategy, launch->static_grid_stride, &kernel_limit);
    if (!queried) {
        return false;
    }
    int threads = options.block_x * options.block_y;
    if (threads > kernel_limit) {
        fprintf(stderr, "O kernel %s comporta ate %d threads por bloco nesta configuracao\n",
                options.strategy_name, kernel_limit);
        return false;
    }

    if (options.workers > 0) {
        launch->grid = dim3(options.workers);
    } else if (options.strategy == STRATEGY_STATIC) {
        launch->grid = dim3(launch->tiles_x, tiles_y);
    } else {
        int blocks_per_sm = 0;
        // Use a ocupacao da variante oficial tambem na rodada instrumentada.
        cudaError_t status = options.strategy == STRATEGY_DYNAMIC ?
            cudaOccupancyMaxActiveBlocksPerMultiprocessor(
                &blocks_per_sm, calc_escape_time_dynamic<false>, threads, 0) :
            cudaOccupancyMaxActiveBlocksPerMultiprocessor(
                &blocks_per_sm, calc_escape_time_warp<false>, threads, 0);
        if (!check_cuda(status, "cudaOccupancyMaxActiveBlocksPerMultiprocessor")) {
            return false;
        }
        if (blocks_per_sm == 0) {
            fprintf(stderr, "O kernel nao comporta %d threads por bloco nesta GPU\n", threads);
            return false;
        }
        TaskIndex available = (TaskIndex)properties.multiProcessorCount * blocks_per_sm;
        TaskIndex work = options.strategy == STRATEGY_DYNAMIC ? launch->total_tiles :
                         ((TaskIndex)options.size * options.size + WARP_BATCH - 1) / WARP_BATCH;
        launch->grid = dim3((unsigned)std::min(available, work));
    }

    if (launch->grid.x > (unsigned)properties.maxGridSize[0] ||
        launch->grid.y > (unsigned)properties.maxGridSize[1]) {
        fprintf(stderr, "Grade %ux%u excede os limites de %s\n",
                launch->grid.x, launch->grid.y, properties.name);
        return false;
    }

    return true;
}

template <bool Measure>
static void launch_kernel(const BenchmarkOptions& options, const LaunchGeometry& launch,
                           Region region, TaskIndex pixels, int32_t* image,
                           TaskIndex* next_task, CycleCount* samples) {
    if (options.strategy == STRATEGY_STATIC && launch.static_grid_stride) {
        calc_escape_time_static<Measure, true><<<launch.grid, launch.block>>>(
            image, options.size, region, launch.tiles_x, launch.total_tiles, samples);
    } else if (options.strategy == STRATEGY_STATIC) {
        calc_escape_time_static<Measure, false><<<launch.grid, launch.block>>>(
            image, options.size, region, launch.tiles_x, launch.total_tiles, samples);
    } else if (options.strategy == STRATEGY_DYNAMIC) {
        calc_escape_time_dynamic<Measure><<<launch.grid, launch.block>>>(
            image, options.size, region, launch.tiles_x, launch.total_tiles, next_task, samples);
    } else {
        calc_escape_time_warp<Measure><<<launch.grid, launch.block>>>(
            image, options.size, region, pixels, next_task, samples);
    }
}

struct Balance {
    double factor = -1.0;
    CycleCount min_cycles = 0;
    CycleCount max_cycles = 0;
    size_t samples = 0;
};

static Balance summarize_balance(const CycleCount* cycles, size_t count) {
    Balance balance;
    for (size_t i = 0; i < count; ++i) {
        if (cycles[i] == 0) {
            continue;
        }
        if (balance.samples == 0 || cycles[i] < balance.min_cycles) {
            balance.min_cycles = cycles[i];
        }
        balance.max_cycles = std::max(balance.max_cycles, cycles[i]);
        ++balance.samples;
    }
    if (balance.samples > 0) {
        balance.factor = (double)(balance.max_cycles - balance.min_cycles) / balance.max_cycles;
    }
    return balance;
}

bool run_mandelbrot_cuda(const BenchmarkOptions& options) {
    cudaDeviceProp properties;
    LaunchGeometry launch;
    if (!get_device_properties(&properties) || !configure_launch(options, properties, &launch)) {
        return false;
    }

    int32_t* host_pixels = nullptr;
    if (!array_alloc(&host_pixels, options.size, options.size)) {
        fprintf(stderr, "Falha de alocacao da matriz no host\n");
        return false;
    }
    std::unique_ptr<int32_t, decltype(&free)> host_image(host_pixels, &free);
    size_t pixel_count = (size_t)options.size * options.size;
    size_t bytes = pixel_count * sizeof(*host_pixels);
    size_t block_count = (size_t)launch.grid.x * launch.grid.y;

    DeviceBuffer<int32_t> image;
    DeviceBuffer<TaskIndex> next_task;
    DeviceBuffer<CycleCount> device_samples;
    CudaEvents events;
    if (!image.allocate(pixel_count, "cudaMalloc(matriz)") ||
        (options.strategy != STRATEGY_STATIC && !next_task.allocate(1, "cudaMalloc(contador)")) ||
        !events.create()) {
        return false;
    }

    std::unique_ptr<CycleCount, decltype(&free)> samples(nullptr, &free);
    if (options.measure_fbc) {
        if (block_count > SIZE_MAX / sizeof(CycleCount)) {
            fprintf(stderr, "A quantidade de blocos excede o limite do vetor de FBC\n");
            return false;
        }
        samples.reset((CycleCount*)malloc(block_count * sizeof(CycleCount)));
        if (!samples) {
            fprintf(stderr, "Falha de alocacao das amostras de FBC no host\n");
            return false;
        }
        if (!device_samples.allocate(block_count, "cudaMalloc(amostras FBC)")) {
            return false;
        }
    }

    bool is_horse = strcmp(options.case_name, "seahorse") == 0;
    Region region;
    region.x_min = is_horse ? HORSE_X_MIN : X_MIN;
    region.y_min = is_horse ? HORSE_Y_MIN : Y_MIN;
    region.x_step = ((is_horse ? HORSE_X_MAX : X_MAX) - region.x_min) / options.size;
    region.y_step = ((is_horse ? HORSE_Y_MAX : Y_MAX) - region.y_min) / options.size;
    region.max_iter = is_horse ? HORSE_MAX_ITER : MAX_ITER;

    bool save_output = strcmp(options.output_file, "-") != 0;
    for (int run = -options.warmup; run < options.repetitions; ++run) {
        if ((next_task.data && !check_cuda(cudaMemset(next_task.data, 0, sizeof(TaskIndex)),
                                           "cudaMemset(contador)")) ||
            !check_cuda(cudaEventRecord(events.start), "cudaEventRecord(start)")) {
            return false;
        }

        if (options.measure_fbc) {
            launch_kernel<true>(options, launch, region, pixel_count, image.data,
                                next_task.data, device_samples.data);
        } else {
            launch_kernel<false>(options, launch, region, pixel_count, image.data,
                                 next_task.data, nullptr);
        }

        float kernel_ms;
        if (!check_cuda(cudaGetLastError(), "Lancamento do kernel") ||
            !events.kernel_time(&kernel_ms)) {
            return false;
        }
        double kernel_s = kernel_ms / 1000.0;

        auto copy_begin = WallClock::now();
        if (!check_cuda(cudaMemcpy(host_pixels, image.data, bytes, cudaMemcpyDeviceToHost),
                        "cudaMemcpy(matriz D2H)")) {
            return false;
        }
        double copy_s = std::chrono::duration<double>(WallClock::now() - copy_begin).count();
        if (run < 0) {
            continue;
        }

        Balance balance;
        if (options.measure_fbc) {
            if (!check_cuda(cudaMemcpy(samples.get(), device_samples.data,
                                       block_count * sizeof(CycleCount), cudaMemcpyDeviceToHost),
                            "cudaMemcpy(amostras FBC D2H)")) {
                return false;
            }
            balance = summarize_balance(samples.get(), block_count);
            if (balance.samples == 0) {
                fprintf(stderr, "O kernel nao produziu amostras de FBC\n");
                return false;
            }
        }

        double write_s = 0.0;
        bool written = save_output && run == options.repetitions - 1;
        if (written) {
            auto write_begin = WallClock::now();
            if (!write_output(host_pixels, pixel_count, options.output_file)) {
                return false;
            }
            write_s = std::chrono::duration<double>(WallClock::now() - write_begin).count();
        }

        double total_s = kernel_s + copy_s;
        printf("cuda_summary case=%s strategy=%s size=%d block_x=%d block_y=%d "
               "grid_x=%u grid_y=%u rep=%d kernel=%.9f d2h=%.9f total=%.9f "
               "write=%.9f output_written=%d fbc=%.9f fbc_min_cycles=%llu "
               "fbc_max_cycles=%llu fbc_samples=%zu\n",
               options.case_name, options.strategy_name, options.size, options.block_x,
               options.block_y, launch.grid.x, launch.grid.y, run + 1, kernel_s,
               copy_s, total_s, write_s, (int)written, balance.factor, balance.min_cycles,
               balance.max_cycles, balance.samples);
        if (options.repetitions == 1) {
            printf("Kernel: %.6f s\nCopia D2H: %.6f s\nTotal: %.6f s\nEscrita: %.6f s\n",
                   kernel_s, copy_s, total_s, write_s);
        }
    }

    return true;
}
