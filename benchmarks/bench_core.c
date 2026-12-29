#include "promenthus.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
#else
#include <pthread.h>
#include <time.h>
#include <unistd.h>
#endif

/* Native C microbenchmarks. Emits one JSON object on stdout. */

static uint64_t now_ns(void) {
#ifdef _WIN32
    static LARGE_INTEGER freq = {0};
    LARGE_INTEGER now;
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&now);
    return (uint64_t)((double)now.QuadPart * 1e9 / (double)freq.QuadPart);
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
#endif
}

static double rss_mb(void) {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS pmc;
    pmc.cb = sizeof(pmc);
    if (GetProcessMemoryInfo(GetCurrentProcess(), &pmc, sizeof(pmc))) {
        return (double)pmc.WorkingSetSize / (1024.0 * 1024.0);
    }
    return 0.0;
#else
    FILE* f = fopen("/proc/self/statm", "r");
    if (!f) return 0.0;
    unsigned long size = 0, resident = 0;
    double mb = 0.0;
    if (fscanf(f, "%lu %lu", &size, &resident) == 2) {
        mb = (double)resident * (double)(unsigned long)sysconf(_SC_PAGESIZE) / (1024.0 * 1024.0);
    }
    fclose(f);
    return mb;
#endif
}

static int cmp_u64(const void* a, const void* b) {
    uint64_t x = *(const uint64_t*)a;
    uint64_t y = *(const uint64_t*)b;
    return (x > y) - (x < y);
}

/* ---------- threaded scaling ---------- */

typedef struct {
    int id;
    volatile int* start;
    volatile int* stop;
    uint64_t count;
} targ_t;

#ifdef _WIN32
static DWORD WINAPI scale_worker(LPVOID p)
#else
static void* scale_worker(void* p)
#endif
{
    targ_t* arg = (targ_t*)p;
    while (!__atomic_load_n(arg->start, __ATOMIC_RELAXED)) {
        /* spin */
    }
    promenthus_sample_in_t batch[256];
    char names[64][PROMENTHUS_MAX_NAME];
    for (int i = 0; i < 64; i++) {
        snprintf(names[i], sizeof(names[i]), "scale.t%d.s%d", arg->id, i);
        batch[i].name = names[i];
        batch[i].value = i;
        batch[i].ts = 1000 + i;
    }
    for (int k = 64; k < 256; k++) {
        batch[k].name = names[k % 64];
        batch[k].value = k;
        batch[k].ts = 2000 + k;
    }
    uint64_t n = 0;
    while (!__atomic_load_n(arg->stop, __ATOMIC_RELAXED)) {
        /* Increment ts per batch so timestamps are fresh and distinct */
        long long base_ts = (long long)(1000 + n);
        for (int k = 0; k < 256; k++) batch[k].ts = base_ts + k;
        promenthus_ingest_batch(batch, 256);
        n += 256;
    }
    arg->count = n;
#ifdef _WIN32
    return 0;
#else
    return NULL;
#endif
}

int main(void) {
    double rss_start = rss_mb();

    /* 1. Single-sample native ingest */
    char sname[PROMENTHUS_MAX_NAME];
    uint64_t t0 = now_ns();
    const uint64_t single_iters = 5000000;
    for (uint64_t i = 0; i < single_iters; i++) {
        snprintf(sname, sizeof(sname), "bench.single.%llu", (unsigned long long)(i % 200));
        promenthus_ingest_sample(sname, (double)(i % 1000), (long long)i);
    }
    uint64_t t1 = now_ns();
    double single_ops_sec = (double)single_iters * 1e9 / (double)(t1 - t0);

    /* 2. Native batch ingest (preallocated array, 10k samples per call, 5M samples) */
    const int bsize = 10000;
    promenthus_sample_in_t* barr = malloc(sizeof(promenthus_sample_in_t) * bsize);
    char (*bnames)[32] = malloc((size_t)bsize * 32);
    for (int i = 0; i < bsize; i++) {
        snprintf(bnames[i], 32, "bench.batch.%d", i % 1000);
        barr[i].name = bnames[i];
        barr[i].value = 1.0;
        barr[i].ts = 100000 + i;
    }
    const int batches = 500; /* 5,000,000 samples */
    t0 = now_ns();
    for (int b = 0; b < batches; b++) {
        long long base_ts = 100000 + (long long)b * bsize;
        for (int i = 0; i < bsize; i++) barr[i].ts = base_ts + i;
        promenthus_ingest_batch(barr, bsize);
    }
    t1 = now_ns();
    double batch_sps = (double)(bsize * batches) * 1e9 / (double)(t1 - t0);

    /* 3. query_last latency (200k queries with prebuilt keys) */
    const int qkeys = 2000;
    char (*qkeys_buf)[32] = malloc((size_t)qkeys * 32);
    for (int i = 0; i < qkeys; i++) snprintf(qkeys_buf[i], 32, "bench.single.%d", i % 200);
    const uint64_t qn = 200000;
    uint64_t* lats = malloc(sizeof(uint64_t) * qn);
    double v;
    long long ts;
    for (uint64_t i = 0; i < 10000; i++) {
        promenthus_query_last(qkeys_buf[i % qkeys], &v, &ts);
    }
    for (uint64_t i = 0; i < qn; i++) {
        uint64_t a = now_ns();
        promenthus_query_last(qkeys_buf[i % qkeys], &v, &ts);
        uint64_t b = now_ns();
        lats[i] = b - a;
    }
    qsort(lats, qn, sizeof(uint64_t), cmp_u64);
    double mean_ns = 0;
    for (uint64_t i = 0; i < qn; i++) mean_ns += (double)lats[i];
    mean_ns /= (double)qn;
    double p50_us = (double)lats[(uint64_t)(qn * 0.50)] / 1000.0;
    double p95_us = (double)lats[(uint64_t)(qn * 0.95)] / 1000.0;
    double p99_us = (double)lats[(uint64_t)(qn * 0.99)] / 1000.0;
    free(lats);

    /* 3b. query_range latency (100 points per series, prebuilt keys) */
    const uint64_t rn = 20000;
    uint64_t* rlats = malloc(sizeof(uint64_t) * rn);
    promenthus_point_t rbuf[100];
    double range_mean_us = 0;
    for (uint64_t i = 0; i < 1000; i++) promenthus_query_range(qkeys_buf[i % qkeys], rbuf, 100);
    for (uint64_t i = 0; i < rn; i++) {
        uint64_t a = now_ns();
        promenthus_query_range(qkeys_buf[i % qkeys], rbuf, 100);
        uint64_t b = now_ns();
        rlats[i] = b - a;
    }
    for (uint64_t i = 0; i < rn; i++) range_mean_us += (double)rlats[i] / 1000.0;
    range_mean_us /= (double)rn;
    free(rlats);
    free(qkeys_buf);

    /* 4. Thread scaling: 1, 2, 4, 8 writer threads over 1.5 s */
    int thread_counts[4] = {1, 2, 4, 8};
    double scale_sps[4];
    for (int ti = 0; ti < 4; ti++) {
        int nt = thread_counts[ti];
        volatile int start = 0, stop = 0;
        targ_t* targs = malloc(sizeof(targ_t) * nt);
#ifdef _WIN32
        HANDLE* hs = malloc(sizeof(HANDLE) * nt);
        for (int i = 0; i < nt; i++) {
            targs[i] = (targ_t){i, &start, &stop, 0};
            hs[i] = CreateThread(NULL, 0, scale_worker, &targs[i], 0, NULL);
        }
        __atomic_store_n(&start, 1, __ATOMIC_RELAXED);
        Sleep(1500);
        __atomic_store_n(&stop, 1, __ATOMIC_RELAXED);
        WaitForMultipleObjects((DWORD)nt, hs, TRUE, 10000);
        for (int i = 0; i < nt; i++) CloseHandle(hs[i]);
        free(hs);
#else
        pthread_t* hs = malloc(sizeof(pthread_t) * nt);
        for (int i = 0; i < nt; i++) {
            targs[i] = (targ_t){i, &start, &stop, 0};
            pthread_create(&hs[i], NULL, scale_worker, &targs[i]);
        }
        __atomic_store_n(&start, 1, __ATOMIC_RELAXED);
        struct timespec ts_sleep = {1, 500000000L};
        nanosleep(&ts_sleep, NULL);
        __atomic_store_n(&stop, 1, __ATOMIC_RELAXED);
        for (int i = 0; i < nt; i++) pthread_join(hs[i], NULL);
        free(hs);
#endif
        uint64_t total = 0;
        for (int i = 0; i < nt; i++) total += targs[i].count;
        free(targs);
        scale_sps[ti] = (double)total / 1.5;
    }

    /* 5. Cardinality scaling to 100,000 active series (total series target) */
    long targets[3] = {1000, 10000, 100000};
    double card_sps[3], card_rss[3], card_qp99[3];
    long max_needed = 100000;
    promenthus_sample_in_t* carr = malloc(sizeof(promenthus_sample_in_t) * 10000);
    char (*cnames)[32] = malloc(10000 * 32);
    long ranges_si[8], ranges_count[8];
    int n_ranges = 0;
    for (int si = 0; si < 3; si++) {
        long target = targets[si];
        long existing = promenthus_series_count();
        long to_create = target > existing ? target - existing : 0;
        uint64_t c0 = now_ns();
        long done = 0;
        while (done < to_create) {
            int n = (int)(to_create - done > 10000 ? 10000 : to_create - done);
            for (int i = 0; i < n; i++) {
                snprintf(cnames[i], 32, "card.c%d.u%d", si, (int)(done + i));
                carr[i].name = cnames[i];
                carr[i].value = (double)(i % 100);
                carr[i].ts = (long long)(done + i);
            }
            promenthus_ingest_batch(carr, n);
            done += n;
        }
        if (done > 0 && n_ranges < 8) {
            ranges_si[n_ranges] = si;
            ranges_count[n_ranges] = done;
            n_ranges++;
        }
        uint64_t c1 = now_ns();
        card_sps[si] = to_create > 0 ? (double)to_create * 1e9 / (double)(c1 - c0) : 0.0;
        card_rss[si] = rss_mb();

        /* query latency against guaranteed-existing keys (prebuilt pool) */
        const int qn2 = 30000;
        uint64_t* ql = malloc(sizeof(uint64_t) * qn2);
        char (*qpool)[32] = malloc((size_t)qn2 * 32);
        for (int i = 0; i < qn2; i++) {
            if (n_ranges > 0) {
                int r = i % n_ranges;
                snprintf(qpool[i], 32, "card.c%ld.u%ld", ranges_si[r], (long)((i / n_ranges) % ranges_count[r]));
            } else {
                snprintf(qpool[i], 32, "bench.batch.%d", i % 1000);
            }
        }
        for (int i = 0; i < qn2; i++) {
            uint64_t a = now_ns();
            promenthus_query_last(qpool[i], &v, &ts);
            uint64_t b = now_ns();
            ql[i] = b - a;
        }
        qsort(ql, qn2, sizeof(uint64_t), cmp_u64);
        card_qp99[si] = (double)ql[(uint64_t)(qn2 * 0.99)] / 1000.0;
        free(ql);
        free(qpool);
    }
    free(carr);
    free(cnames);

    double rss_end = rss_mb();

    printf("{\n");
    printf("  \"ingest_single_ops_per_sec\": %.0f,\n", single_ops_sec);
    printf("  \"ingest_batch_samples_per_sec\": %.0f,\n", batch_sps);
    printf("  \"query_last_us\": {\"mean\": %.4f, \"p50\": %.4f, \"p95\": %.4f, \"p99\": %.4f},\n",
           mean_ns / 1000.0, p50_us, p95_us, p99_us);
    printf("  \"query_range_100_mean_us\": %.4f,\n", range_mean_us);
    printf("  \"thread_scaling\": [");
    for (int i = 0; i < 4; i++) printf("{\"threads\": %d, \"samples_per_sec\": %.0f}%s",
                                        thread_counts[i], scale_sps[i], i < 3 ? ", " : "");
    printf("],\n");
    printf("  \"cardinality\": [");
    for (int i = 0; i < 3; i++) printf("{\"target_series\": %ld, \"create_samples_per_sec\": %.0f, \"rss_mb\": %.1f, \"query_last_p99_us\": %.4f}%s",
                                       targets[i], card_sps[i], card_rss[i], card_qp99[i], i < 2 ? ", " : "");
    printf("],\n");
    printf("  \"rss_start_mb\": %.1f,\n  \"rss_end_mb\": %.1f\n", rss_start, rss_end);
    printf("}\n");

    free(barr);
    free(bnames);
    return 0;
}
