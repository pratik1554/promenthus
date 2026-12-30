#include "promenthus.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <pthread.h>
#include <time.h>
#endif

#define WRITERS 4
#define READERS 4
#define SAMPLERS 2
#define TOTAL_THREADS (WRITERS + READERS + SAMPLERS)

typedef struct {
    int id;
    volatile int stop;
} worker_arg_t;

static volatile long failures = 0;

static void msleep(int ms) {
#ifdef _WIN32
    Sleep((DWORD)ms);
#else
    struct timespec ts;
    ts.tv_sec = ms / 1000;
    ts.tv_nsec = (long)(ms % 1000) * 1000000L;
    nanosleep(&ts, NULL);
#endif
}

static void writer_loop(worker_arg_t* arg) {
    promenthus_sample_in_t batch[64];
    char names[8][PROMENTHUS_MAX_NAME];
    for (int i = 0; i < 8; i++) {
        if (i < 2) {
            snprintf(names[i], sizeof(names[i]), "stress.shared.%d", i);
        } else {
            snprintf(names[i], sizeof(names[i]), "stress.w%d.s%d", arg->id, i - 2);
        }
        batch[i].name = names[i];
        batch[i].value = 0.0;
        batch[i].ts = 1000;
    }
    int i = 0;
    long seq = 0;
    while (!__atomic_load_n(&arg->stop, __ATOMIC_RELAXED)) {
        /* Mix overlapping names (64 slots from 8 names) to stress same-series and cross-series locks */
        for (int k = 0; k < 64; k++) {
            int ni = (k + i) % 8;
            batch[k].name = names[ni];
            batch[k].value = (double)(seq % 1000) + ni;
            long long ts = 1000 + (seq % 200) - (seq % 7 == 0 ? 5 : 0);
            batch[k].ts = ts;
        }
        int rc = promenthus_ingest_batch(batch, 64);
        if (rc != 0) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
        seq++;
        i = (i + 3) % 8;
    }
}

static void reader_loop(worker_arg_t* arg) {
    promenthus_point_t pts[128];
    char namebuf[PROMENTHUS_MAX_NAME];
    char tiny[8];
    while (!__atomic_load_n(&arg->stop, __ATOMIC_RELAXED)) {
        for (int s = 0; s < 2; s++) {
            char sname[PROMENTHUS_MAX_NAME];
            snprintf(sname, sizeof(sname), "stress.shared.%d", s);
            double v = 0;
            long long ts = 0;
            int rc = promenthus_query_last(sname, &v, &ts);
            if (rc == 0 && !isfinite(v)) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
            if (rc != 0 && rc != -3) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);

            int n = promenthus_query_range(sname, pts, 128);
            if (n < 0 && n != -3) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
            if (n > 128 || n > PROMENTHUS_POINTS_PER_SERIES) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
            for (int k = 0; k < n; k++) {
                if (!isfinite(pts[k].value)) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
            }
        }
        int count = promenthus_series_count();
        if (count < 0) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
        if (count > 0) {
            if (promenthus_series_name(arg->id % count, namebuf, sizeof(namebuf)) != 0) {
                __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
            }
            if (promenthus_series_name(arg->id % count, tiny, sizeof(tiny)) != 0 || tiny[7] != '\0') {
                __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
            }
        }
    }
}

static void sampler_loop(worker_arg_t* arg) {
    promenthus_host_stats_t hs;
    promenthus_process_info_t procs[16];
    int tick = 0;
    while (!__atomic_load_n(&arg->stop, __ATOMIC_RELAXED)) {
        promenthus_host_stats(&hs);
        int n = promenthus_top_processes(procs, 16, tick & 1);
        if (n < 0 && n != -4) __atomic_fetch_add(&failures, 1, __ATOMIC_RELAXED);
        tick++;
        msleep(2);
    }
}

#ifdef _WIN32
static DWORD WINAPI win_writer(LPVOID p) { writer_loop((worker_arg_t*)p); return 0; }
static DWORD WINAPI win_reader(LPVOID p) { reader_loop((worker_arg_t*)p); return 0; }
static DWORD WINAPI win_sampler(LPVOID p) { sampler_loop((worker_arg_t*)p); return 0; }
#else
static void* posix_writer(void* p) { writer_loop((worker_arg_t*)p); return NULL; }
static void* posix_reader(void* p) { reader_loop((worker_arg_t*)p); return NULL; }
static void* posix_sampler(void* p) { sampler_loop((worker_arg_t*)p); return NULL; }
#endif

int main(void) {
    worker_arg_t args[TOTAL_THREADS];
    for (int i = 0; i < TOTAL_THREADS; i++) {
        args[i].id = i;
        args[i].stop = 0;
    }

#ifdef _WIN32
    HANDLE handles[TOTAL_THREADS];
    for (int i = 0; i < WRITERS; i++) handles[i] = CreateThread(NULL, 0, win_writer, &args[i], 0, NULL);
    for (int i = 0; i < READERS; i++) handles[WRITERS + i] = CreateThread(NULL, 0, win_reader, &args[WRITERS + i], 0, NULL);
    for (int i = 0; i < SAMPLERS; i++) handles[WRITERS + READERS + i] = CreateThread(NULL, 0, win_sampler, &args[WRITERS + READERS + i], 0, NULL);
    Sleep(2500);
    for (int i = 0; i < TOTAL_THREADS; i++) {
        __atomic_store_n(&args[i].stop, 1, __ATOMIC_RELAXED);
        WaitForSingleObject(handles[i], 10000);
        CloseHandle(handles[i]);
    }
#else
    pthread_t handles[TOTAL_THREADS];
    for (int i = 0; i < WRITERS; i++) pthread_create(&handles[i], NULL, posix_writer, &args[i]);
    for (int i = 0; i < READERS; i++) pthread_create(&handles[WRITERS + i], NULL, posix_reader, &args[WRITERS + i]);
    for (int i = 0; i < SAMPLERS; i++) pthread_create(&handles[WRITERS + READERS + i], NULL, posix_sampler, &args[WRITERS + READERS + i]);
    msleep(2500);
    for (int i = 0; i < TOTAL_THREADS; i++) {
        __atomic_store_n(&args[i].stop, 1, __ATOMIC_RELAXED);
        pthread_join(handles[i], NULL);
    }
#endif

    int fail_count = __atomic_load_n(&failures, __ATOMIC_RELAXED);
    if (fail_count > 0) {
        fprintf(stderr, "stress test failed with %d invariant errors\n", fail_count);
        fflush(stderr);
        fflush(stdout);
        return 1;
    }
    fprintf(stderr, "concurrency stress test passed (%d writers, %d readers, %d samplers)\n", WRITERS, READERS, SAMPLERS);
    fflush(stderr);
    fflush(stdout);
    return 0;
}
