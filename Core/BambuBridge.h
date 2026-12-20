#pragma once
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#if defined(_WIN32)
#define BS_API __declspec(dllexport)
#else
#define BS_API __attribute__((visibility("default"))) __attribute__((used))
#endif
typedef struct BSJob BSJob;
BS_API const char* bs_engine_version(void);
// JSON workspace request; response is thread-local until the next call on that thread.
BS_API const char* bs_workspace(const char* request);
BS_API BSJob* bs_job_create(void);
// Run on a worker isolate. Coordinates are millimetres in printer bed space.
// The buffers must remain valid until this synchronous function returns.
BS_API int bs_job_run(BSJob*, const float* triangles, size_t triangle_count,
                     const char* profile_path, const char* options_json, const char* output_path);
BS_API float bs_job_progress(const BSJob*);
BS_API void bs_job_cancel(BSJob*);
// Only read result/error after bs_job_run has returned.
BS_API const char* bs_job_result(const BSJob*);
BS_API const char* bs_job_error(const BSJob*);
// Destroy only after the worker has finished, including after cancellation.
BS_API void bs_job_destroy(BSJob*);
#ifdef __cplusplus
}
#endif
