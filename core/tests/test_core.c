#include "promenthus.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;

#define CHECK(cond, msg)                                        \
    do {                                                        \
        if (!(cond)) {                                          \
            printf("FAIL: %s (line %d)\n", msg, __LINE__);      \
            failures++;                                         \
        }                                                       \
    } while (0)

int main(void) {
    double v = 0;
    long long ts = 0;

    CHECK(strncmp(promenthus_version(), "promenthus-core ", 16) == 0, "version string");

    /* basics */
    CHECK(promenthus_ingest_sample("t.a", 1.5, 100) == 0, "ingest ok");
    CHECK(promenthus_query_last("t.a", &v, &ts) == 0, "query_last ok");
    CHECK(v == 1.5 && ts == 100, "query_last values");

    /* invalid names rejected */
    CHECK(promenthus_ingest_sample("", 1, 1) == -1, "empty name rejected");
    CHECK(promenthus_ingest_sample(NULL, 1, 1) == -1, "null name rejected");
    char longname[200];
    memset(longname, 'x', sizeof(longname) - 1);
    longname[sizeof(longname) - 1] = 0;
    CHECK(promenthus_ingest_sample(longname, 1, 1) == -1, "long name rejected");
    CHECK(promenthus_query_last("missing.series", &v, &ts) == -3, "missing series -3");

    /* batch is validated atomically: an invalid name rejects the whole batch */
    int before = promenthus_series_count();
    promenthus_sample_in_t bad[2] = {{"t.atomic.a", 1, 1}, {"", 2, 2}};
    CHECK(promenthus_ingest_batch(bad, 2) == -1, "batch with invalid name rejected");
    CHECK(promenthus_series_count() == before, "batch invalid atomic (no new series)");

    /* same timestamp overwrites the last point instead of appending */
    promenthus_sample_in_t dup[2] = {{"t.dup", 1.0, 50}, {"t.dup", 9.0, 50}};
    CHECK(promenthus_ingest_batch(dup, 2) == 0, "duplicate batch ok");
    promenthus_point_t pts[8];
    int n = promenthus_query_range("t.dup", pts, 8);
    CHECK(n == 1, "same ts does not append a second point");
    CHECK(pts[0].value == 9.0, "same ts overwrites value");

    /* ring growth 16 -> ... -> 4096 and wrap-around */
    static promenthus_point_t big[4300];
    for (int i = 0; i < 4300; i++) {
        promenthus_ingest_sample("t.wrap", (double)i, i);
    }
    n = promenthus_query_range("t.wrap", big, 4300);
    CHECK(n == 4096, "ring capped at 4096 points");
    CHECK(big[0].value == 204.0 && big[4095].value == 4299.0, "ring keeps newest 4096 in order");

    int small_n = promenthus_query_range("t.wrap", big, 5);
    CHECK(small_n == 5, "range honours max_points");
    CHECK(big[0].value == 4295.0 && big[4].value == 4299.0, "range returns the newest tail");

    promenthus_ingest_sample("t.wrap", -1, 1);
    promenthus_ingest_sample("t.wrap", 77, 205);
    n = promenthus_query_range("t.wrap", big, 4300);
    CHECK(n == 4096 && big[0].ts == 204 && big[1].value == 77, "wrapped ring corrections");
    CHECK(promenthus_query_last("t.wrap", &v, &ts) == 0 && ts == 4299, "late data keeps latest");
    for (int i = 0; i < 4100; ++i) promenthus_ingest_sample("t.gap", i, i * 2);
    promenthus_ingest_sample("t.gap", 99, 11);
    n = promenthus_query_range("t.gap", big, 4300);
    CHECK(n == 4096 && big[0].ts == 10 && big[1].ts == 11 && big[2].ts == 12,
          "late insert evicts only oldest point");
    for (int i = 1; i < n; ++i) CHECK(big[i-1].ts < big[i].ts, "strict timestamp order");

    /* series listing */
    CHECK(promenthus_series_count() >= 3, "series count");
    char name[128];
    CHECK(promenthus_series_name(0, name, sizeof(name)) == 0, "series_name(0) ok");
    CHECK(name[0] != 0, "series_name non-empty");
    CHECK(promenthus_series_name(99999, name, sizeof(name)) == -3, "series_name out of range -3");
    CHECK(promenthus_series_name(-1, name, sizeof(name)) == -1, "series_name negative -1");

    /* host telemetry sanity (first call warms CPU/disk deltas on both platforms) */
    promenthus_host_stats_t hs;
    int hrc = promenthus_host_stats(&hs);
#ifdef _WIN32
    CHECK(hrc == 0, "host_stats ok");
    CHECK(hs.mem_total_bytes > 0, "host mem_total > 0");
    CHECK(hs.mem_used_bytes <= hs.mem_total_bytes, "host mem_used <= total");
    CHECK(hs.disk_total_bytes > 0, "host disk_total > 0");
    int prc = promenthus_top_processes(NULL, 0, 0);
    CHECK(prc == -1, "top_processes null rejected");
#elif defined(__linux__)
    CHECK(hrc == 0, "host_stats ok on linux");
    CHECK(hs.cpu_percent >= 0.0 && hs.cpu_percent <= 100.0, "linux cpu_percent range");
    CHECK(hs.mem_total_bytes > 0, "linux mem_total > 0");
    CHECK(hs.mem_used_bytes <= hs.mem_total_bytes, "linux mem_used <= total");
    CHECK(hs.mem_percent >= 0.0 && hs.mem_percent <= 100.0, "linux mem_percent range");
    CHECK(hs.disk_total_bytes > 0, "linux disk_total > 0");
    CHECK(hs.disk_percent >= 0.0 && hs.disk_percent <= 100.0, "linux disk_percent range");
    CHECK(hs.disk_read_bps >= 0.0 && hs.disk_write_bps >= 0.0, "linux disk bps non-negative");
    CHECK(hs.disk_read_iops >= 0.0 && hs.disk_write_iops >= 0.0, "linux disk iops non-negative");
    int prc = promenthus_top_processes(NULL, 0, 0);
    CHECK(prc == -1, "top_processes null rejected");
#else
    CHECK(hrc == -4, "host_stats unavailable on this platform");
#endif

#if defined(_WIN32) || defined(__linux__)
    {
        promenthus_process_info_t plist[16];
        int pn = promenthus_top_processes(plist, 16, 1);
        CHECK(pn > 0, "top_processes by memory returns entries");
        int sorted_desc = 1;
        for (int i = 1; i < pn; i++) {
            if (plist[i].mem_bytes > plist[i - 1].mem_bytes) sorted_desc = 0;
        }
        CHECK(sorted_desc, "top_processes memory sort is descending");
    }
#endif

    /* Isolated promenthus_ctx_t instances: independent state and clean destruction */
    promenthus_ctx_t* ctx = promenthus_create();
    CHECK(ctx != NULL, "promenthus_create returns context");
    if (ctx) {
        CHECK(promenthus_ctx_series_count(ctx) == 0, "fresh ctx is empty (no global state leak)");
        CHECK(promenthus_ctx_ingest_sample(ctx, "ctx.a", 3.25, 500) == 0, "ctx ingest_sample ok");
        double cv = 0;
        long long cts = 0;
        CHECK(promenthus_ctx_query_last(ctx, "ctx.a", &cv, &cts) == 0 && cv == 3.25 && cts == 500, "ctx query_last isolated");
        CHECK(promenthus_query_last("ctx.a", &cv, &cts) == -3, "default global instance has no ctx.a series");
        promenthus_sample_in_t cbad[2] = {{"ctx.new", 1, 10}, {"", 2, 11}};
        CHECK(promenthus_ctx_ingest_batch(ctx, cbad, 2) == -1, "ctx invalid batch rejected");
        CHECK(promenthus_ctx_series_count(ctx) == 1, "ctx failed batch atomic");
        promenthus_point_t cpts[8];
        for (int i = 0; i < 10; i++) promenthus_ctx_ingest_sample(ctx, "ctx.a", (double)i, 501 + i);
        int cn = promenthus_ctx_query_range(ctx, "ctx.a", cpts, 8);
        CHECK(cn == 8 && cpts[0].ts == 503 && cpts[7].ts == 510, "ctx query_range returns newest sorted tail");
        char cname[64];
        CHECK(promenthus_ctx_series_name(ctx, 0, cname, sizeof(cname)) == 0, "ctx series_name works");
        promenthus_destroy(ctx);
    }
    promenthus_ctx_t* ctx2 = promenthus_create();
    CHECK(ctx2 != NULL && promenthus_ctx_series_count(ctx2) == 0, "second ctx fresh after destroy");
    promenthus_destroy(ctx2);
    promenthus_destroy(NULL); /* NULL-safe */

    if (failures > 0) {
        printf("%d C test failure(s)\n", failures);
        return 1;
    }
    printf("all C tests passed\n");
    return 0;
}
