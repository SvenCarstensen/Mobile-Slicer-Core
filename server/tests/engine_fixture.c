#include "../../Core/BambuBridge.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct BSJob {
    _Atomic float progress;
    char result[8192];
    const char* error;
};

static const char* field(const char* json, const char* name, char* target, size_t size) {
    char key[64];
    snprintf(key, sizeof(key), "\"%s\":\"", name);
    const char* start = strstr(json, key);
    if (!start) return NULL;
    start += strlen(key);
    const char* end = strchr(start, '"');
    if (!end || (size_t)(end - start) >= size) return NULL;
    memcpy(target, start, end - start);
    target[end - start] = 0;
    return target;
}

static int contents(const char* path, const char* value) {
    FILE* file = fopen(path, "wb");
    if (!file) return 0;
    fputs(value, file);
    return fclose(file) == 0;
}

const char* bs_engine_version(void) {
    return "OrcaSlicer 2.5.4 (fixture) · Mobile Slicer test";
}

const char* bs_workspace(const char* request) {
    static char response[8192];
    char path[2048], directory[2048], input[2048], second[2048];
    if (getenv("MOBILE_SLICER_TOKEN") || getenv("MOBILE_SLICER_TOKEN_FILE"))
        return "{\"error\":\"Token leaked to worker\"}";
    if (strstr(request, "\"operation\":\"schema\""))
        return "{\"result\":{\"fields\":[]}}";
    // Exit before producing a response without sending a crash signal.
    if (strstr(request, "\"action\":\"sphere\"")) _Exit(1);
    if (strstr(request, "\"action\":\"cylinder\"")) sleep(5);
    if (strstr(request, "\"action\":\"text\"") && strstr(request, "\"text\":\"invalid-path\""))
        return "{\"result\":{\"objects\":[{\"path\":\"/outside.stl\"}]}}";
    if (strstr(request, "\"operation\":\"preview\"")) {
        if (!field(request, "path", input, sizeof(input)) || access(input, R_OK) ||
            !field(request, "output", path, sizeof(path)) || !contents(path, "{\"layers\":[]}"))
            return "{\"error\":\"Preview paths were not localized\"}";
        snprintf(response, sizeof(response), "{\"result\":{\"path\":\"%s\",\"segments\":0}}", path);
        return response;
    }
    if (strstr(request, "\"operation\":\"project\"")) {
        if (!field(request, "path", input, sizeof(input)) || access(input, R_OK) ||
            !field(request, "localPath", second, sizeof(second)) || access(second, R_OK) ||
            !strstr(request, "\"tablet\":") ||
            !field(request, "path", path, sizeof(path))) {
            return "{\"error\":\"Project paths were not localized\"}";
        }
        // The worker sets the top-level output path after the input object list.
        const char* tail = strstr(request, "/native/project.3mf");
        if (!tail) return "{\"error\":\"Missing project path\"}";
        while (tail > request && tail[-1] != '"') --tail;
        size_t length = strcspn(tail, "\"");
        if (length >= sizeof(path)) return "{\"error\":\"Invalid project path\"}";
        memcpy(path, tail, length);
        path[length] = 0;
        if (!contents(path, "project")) return "{\"error\":\"Failed to save project\"}";
        snprintf(response, sizeof(response), "{\"result\":{\"path\":\"%s\"}}", path);
        return response;
    }
    if (strstr(request, "\"action\":\"difference\"")) {
        if (!field(request, "path", input, sizeof(input)) || access(input, R_OK) ||
            !field(request, "other", second, sizeof(second)) || access(second, R_OK))
            return "{\"error\":\"Boolean mesh paths were not localized\"}";
    }
    if (!field(request, "directory", directory, sizeof(directory)))
        return "{\"error\":\"Missing output directory\"}";
    const char* filename = strstr(request, "\"operation\":\"import\"") ? "object-0.stl" : "result-0.stl";
    snprintf(path, sizeof(path), "%s/%s", directory, filename);
    if (!contents(path, "mesh"))
        return "{\"error\":\"Could not create mesh\"}";
    snprintf(response, sizeof(response),
             "{\"result\":{\"objects\":[{\"name\":\"Fixture\",\"path\":\"%s\"}]}}", path);
    return response;
}

BSJob* bs_job_create(void) {
    return calloc(1, sizeof(BSJob));
}

int bs_job_run(BSJob* job, const float* vertices, size_t count,
               const char* profile, const char* options, const char* output) {
    char package[2048];
    if (count != 1 || vertices[0] != 3.25f || access(profile, R_OK)) {
        job->error = "Invalid triangle buffer or profile";
        return 1;
    }
    job->progress = 0.6f;
    usleep(650000);
    if (!contents(output, "G0 X3.25\n") ||
        (field(options, "package_path", package, sizeof(package)) && !contents(package, "package"))) {
        job->error = "Could not write slice fixture";
        return 1;
    }
    snprintf(job->result, sizeof(job->result), "{\"path\":\"%s\"}", output);
    return 0;
}

float bs_job_progress(const BSJob* job) { return job->progress; }
void bs_job_cancel(BSJob* job) { (void)job; }
const char* bs_job_result(const BSJob* job) { return job->result; }
const char* bs_job_error(const BSJob* job) { return job->error; }
void bs_job_destroy(BSJob* job) { free(job); }
