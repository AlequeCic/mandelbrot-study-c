#include "settings.h"

#include <errno.h>
#include <string>
#ifdef _WIN32
#include <direct.h>
#else
#include <sys/stat.h>
#endif

int array_alloc(int32_t** array, int rows, int columns) {
    if (array == NULL || rows <= 0 || columns <= 0) {
        return 0;
    }

    if ((size_t)rows > SIZE_MAX / sizeof(**array) / (size_t)columns) {
        *array = NULL;
        return 0;
    }

    size_t pixel_count = (size_t)rows * (size_t)columns;
    *array = (int32_t*)malloc(sizeof(**array) * pixel_count);
    return *array != NULL;
}

int read_output(int32_t* array, size_t count, const char* file_name) {
    char output_directory[256];
    snprintf(output_directory, sizeof(output_directory), "%s/%s", OUTPUT_ESCAPE_BIN, file_name);

    FILE* fp = fopen(output_directory, "rb");
    if (fp) {
        size_t items_read = fread(array, sizeof(*array), count, fp);
        fclose(fp);
        if (items_read != count) {
            fprintf(stderr, "Unexpected size for %s\n", output_directory);
            return 0;
        }
        printf("Read the file %s with success\n", output_directory);
        return 1;
    } else {
        printf("Didn't find file named %s\n", output_directory);
        return 0;
    }
}

int write_output(const int32_t* array, size_t count, const char* file_name) {
#ifdef _WIN32
    int status = _mkdir(OUTPUT_ESCAPE_BIN);
#else
    int status = mkdir(OUTPUT_ESCAPE_BIN, 0777);
#endif
    if (status != 0 && errno != EEXIST) {
        fprintf(stderr, "Erro ao criar %s: %s\n", OUTPUT_ESCAPE_BIN, strerror(errno));
        return 0;
    }

    std::string path = std::string(OUTPUT_ESCAPE_BIN) + "/" + file_name;
    FILE* fp = fopen(path.c_str(), "wb");
    if (!fp) {
        fprintf(stderr, "Erro ao abrir %s: %s\n", path.c_str(), strerror(errno));
        return 0;
    }

    size_t written = fwrite(array, sizeof(*array), count, fp);
    int close_status = fclose(fp);
    if (written != count || close_status != 0) {
        fprintf(stderr, "Escrita incompleta em %s\n", path.c_str());
        return 0;
    }
    return 1;
}
