#include "settings.h"

#include <errno.h>
#include <limits.h>

static void print_usage(FILE* stream, const char* program) {
    fprintf(stream,
            "Use: %s <static|dynamic|warp> <standard|seahorse> [tamanho=4096] "
            "[block_x=16] [block_y=16] [saida.bin|-]\n"
            "    [--warmup N] [--repetitions N] [--workers N] [--fbc]\n"
            "    %s --device-info\n",
            program, program);
}

static bool parse_int(const char* text, int minimum, int* value) {
    char* end = nullptr;
    errno = 0;
    long parsed = strtol(text, &end, 10);
    if (end == text || *end != '\0' || errno == ERANGE ||
        parsed < minimum || parsed > INT_MAX) {
        return false;
    }
    *value = (int)parsed;
    return true;
}

static bool parse_options(int argc, char** argv, BenchmarkOptions* options) {
    if (argc < 3) {
        return false;
    }

    options->strategy_name = argv[1];
    if (strcmp(argv[1], "static") == 0) {
        options->strategy = STRATEGY_STATIC;
    } else if (strcmp(argv[1], "dynamic") == 0) {
        options->strategy = STRATEGY_DYNAMIC;
    } else if (strcmp(argv[1], "warp") == 0) {
        options->strategy = STRATEGY_WARP;
    } else {
        return false;
    }

    options->case_name = argv[2];
    if (strcmp(argv[2], "standard") == 0) {
        options->output_file = CUDA_ESCAPE_FILE_NAME;
    } else if (strcmp(argv[2], "seahorse") == 0) {
        options->output_file = HORSE_CUDA_ESCAPE_FILE_NAME;
    } else {
        return false;
    }

    options->size = MAX_ROWS;
    options->block_x = BLOCK_X;
    options->block_y = BLOCK_Y;
    options->repetitions = 1;
    int arg = 3;
    int* positional[] = {&options->size, &options->block_x, &options->block_y};
    for (int* option : positional) {
        if (arg == argc || strncmp(argv[arg], "--", 2) == 0) {
            break;
        }
        if (!parse_int(argv[arg++], 1, option)) {
            return false;
        }
    }
    if (arg < argc && strncmp(argv[arg], "--", 2) != 0) {
        options->output_file = argv[arg++];
    }

    while (arg < argc) {
        const char* flag = argv[arg++];
        if (strcmp(flag, "--fbc") == 0) {
            options->measure_fbc = true;
            continue;
        }

        int* value = nullptr;
        int minimum = 1;
        if (strcmp(flag, "--warmup") == 0) {
            value = &options->warmup;
            minimum = 0;
        } else if (strcmp(flag, "--repetitions") == 0) {
            value = &options->repetitions;
        } else if (strcmp(flag, "--workers") == 0) {
            value = &options->workers;
        }
        if (value == nullptr || arg == argc || !parse_int(argv[arg++], minimum, value)) {
            return false;
        }
    }

    return true;
}

int main(int argc, char** argv) {
    if (argc == 2 && strcmp(argv[1], "--help") == 0) {
        print_usage(stdout, argv[0]);
        return EXIT_SUCCESS;
    }
    if (argc == 2 && strcmp(argv[1], "--device-info") == 0) {
        return print_cuda_device_info() ? EXIT_SUCCESS : EXIT_FAILURE;
    }

    BenchmarkOptions options = {};
    if (!parse_options(argc, argv, &options)) {
        print_usage(stderr, argv[0]);
        return EXIT_FAILURE;
    }
    return run_mandelbrot_cuda(options) ? EXIT_SUCCESS : EXIT_FAILURE;
}
