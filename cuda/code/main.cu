#include "settings.h"

int main(int argc, char** argv) {
    int ok = (argc >= 3);
    int is_static = ok && strcmp(argv[1], "static") == 0;
    int is_dynamic = ok && strcmp(argv[1], "dynamic") == 0;
    int is_warp = ok && strcmp(argv[1], "warp") == 0;
    int is_horse = ok && strcmp(argv[2], "seahorse") == 0;
    int is_standard = ok && strcmp(argv[2], "standard") == 0;
    int size = (argc > 3) ? atoi(argv[3]) : MAX_ROWS;
    int block_x = (argc > 4) ? atoi(argv[4]) : BLOCK_X;
    int block_y = (argc > 5) ? atoi(argv[5]) : BLOCK_Y;

    const char* default_name = is_horse ? HORSE_CUDA_ESCAPE_FILE_NAME : CUDA_ESCAPE_FILE_NAME;
    const char* output_file  = (argc > 6) ? argv[6] : default_name;

    // Validando entrada
    if (!(is_static || is_dynamic || is_warp) || !(is_horse || is_standard) ||
        size <= 0 || block_x <= 0 || block_y <= 0 || block_x * block_y > 1024) {
        printf("Use: %s <static|dynamic|warp> <standard|seahorse> [tamanho=4096] [block_x=16] [block_y=16] [saida.bin]\n", argv[0]);
        return 1;
    }

    int strategy = STRATEGY_STATIC;
    if (is_dynamic) {
        strategy = STRATEGY_DYNAMIC;
    } else if (is_warp) {
        strategy = STRATEGY_WARP;
    }

    int32_t* escape_time_array = NULL;
    size_t pixel_count = (size_t)size * (size_t)size;

    if (!array_alloc(&escape_time_array, size, size)) {
        fprintf(stderr, "Falha de alocacao no host\n");
        return 1;
    }

    // Inicializando contexto CUDA
    cudaFree(0);

    float kernel_ms = 0.0f;
    float copy_ms = 0.0f;

    if (!calc_mandelbrot_cuda(escape_time_array, size, is_horse, strategy,
                              block_x, block_y, &kernel_ms, &copy_ms)) {
        free(escape_time_array);
        return 1;
    }

    //medindo tempo de escrita  em disco
    struct timespec w_start, w_end;
    timespec_get(&w_start, TIME_UTC);
    int written = write_output(escape_time_array, pixel_count, output_file);
    timespec_get(&w_end, TIME_UTC);

    if (!written) {
        free(escape_time_array);
        return 1;
    }

    double write_s = (w_end.tv_sec - w_start.tv_sec) + (w_end.tv_nsec - w_start.tv_nsec) / 1e9;

    printf("Kernel: %.6f s\n", kernel_ms / 1000.0f);
    printf("Copia D2H: %.6f s\n", copy_ms / 1000.0f);
    printf("Total: %.6f s\n", (kernel_ms + copy_ms) / 1000.0f);
    printf("Escrita: %.6f s\n", write_s);

    free(escape_time_array);
    return 0;
}
