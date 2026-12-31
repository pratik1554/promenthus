#ifndef PROMENTHUS_H
#define PROMENTHUS_H

#ifdef _WIN32
#ifdef PROMENTHUS_BUILD
#define PROM_API __declspec(dllexport)
#else
#define PROM_API __declspec(dllimport)
#endif
#else
#define PROM_API __attribute__((visibility("default")))
#endif

#define PROMENTHUS_MAX_NAME 128
#define PROMENTHUS_POINTS_PER_SERIES 4096

/*
 * Return codes used across the API:
 *    0  success
 *   -1  invalid argument (including names longer than PROMENTHUS_MAX_NAME - 1)
 *   -2  allocation failure / series capacity exhausted
 *   -3  series not found (or index out of range)
 *   -4  host telemetry unavailable (unsupported platform or collection failure)
 */

typedef struct {
    double value;
    long long ts;
} promenthus_point_t;

typedef struct {
    char name[64];
    unsigned int pid;
    double cpu_percent;
    unsigned long long mem_bytes;
} promenthus_process_info_t;

typedef struct {
    double cpu_percent;
    unsigned long long mem_total_bytes;
    unsigned long long mem_used_bytes;
    double mem_percent;
    double disk_read_bps;
    double disk_write_bps;
    double disk_read_iops;
    double disk_write_iops;
    unsigned long long disk_total_bytes;
    unsigned long long disk_used_bytes;
    double disk_percent;
    long long sampled_at;
    double net_rx_bps;
    double net_tx_bps;
} promenthus_host_stats_t;

typedef struct {
    const char* name;
    double value;
    long long ts;
} promenthus_sample_in_t;

#ifdef __cplusplus
extern "C" {
#endif

PROM_API const char* promenthus_version(void);

/* Append a sample to the named series, creating it if needed. */
PROM_API int promenthus_ingest_sample(const char* name, double value, long long ts);

/*
 * Append a batch of samples. Names are validated before any write, so a batch
 * with an invalid entry (-1) is rejected without side effects.
 */
PROM_API int promenthus_ingest_batch(const promenthus_sample_in_t* samples, int count);

/* Get the most recent sample of a series. Either output pointer may be NULL. */
PROM_API int promenthus_query_last(const char* name, double* value_out, long long* ts_out);

/*
 * Copy up to max_points samples, oldest first, into out.
 * Returns the number of points copied (>= 0), or a negative error code.
 */
PROM_API int promenthus_query_range(const char* name, promenthus_point_t* out, int max_points);

PROM_API int promenthus_series_count(void);

/* Copy the name of the series at index into out (NUL-terminated, truncated to out_len - 1). */
PROM_API int promenthus_series_name(int index, char* out, int out_len);

/*
 * Isolated core instances (lock-striped into 64 shards). The global functions above
 * operate on a default shared instance; use promenthus_create/promenthus_destroy for
 * independent embedded instances. Destroy while no other threads are calling ctx functions.
 */
typedef struct promenthus_core promenthus_ctx_t;

PROM_API promenthus_ctx_t* promenthus_create(void);
PROM_API void promenthus_destroy(promenthus_ctx_t* ctx);

PROM_API int promenthus_ctx_ingest_sample(promenthus_ctx_t* ctx, const char* name, double value, long long ts);
PROM_API int promenthus_ctx_ingest_batch(promenthus_ctx_t* ctx, const promenthus_sample_in_t* samples, int count);
PROM_API int promenthus_ctx_query_last(promenthus_ctx_t* ctx, const char* name, double* value_out, long long* ts_out);
PROM_API int promenthus_ctx_query_range(promenthus_ctx_t* ctx, const char* name, promenthus_point_t* out, int max_points);
PROM_API int promenthus_ctx_series_count(promenthus_ctx_t* ctx);
PROM_API int promenthus_ctx_series_name(promenthus_ctx_t* ctx, int index, char* out, int out_len);

/*
 * Sample host resource usage (CPU, memory, disk I/O, disk space).
 * Rate-based fields are computed from deltas, so call this on a fixed interval;
 * the first call reports 0 for rates.
 */
PROM_API int promenthus_host_stats(promenthus_host_stats_t* out);

/*
 * Snapshot running processes sorted descending by CPU% (sort_by_memory == 0) or by
 * working-set bytes (sort_by_memory != 0), evaluated over all sampled processes.
 * First call reports 0 CPU. Returns number of entries written (<= max_count), or negative.
 */
PROM_API int promenthus_top_processes(promenthus_process_info_t* out, int max_count, int sort_by_memory);

#ifdef __cplusplus
}
#endif

#endif
