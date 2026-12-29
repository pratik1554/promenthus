#include "promenthus.h"

#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
static SRWLOCK g_lock = SRWLOCK_INIT;
static void lock_read(void) { AcquireSRWLockShared(&g_lock); }
static void lock_write(void) { AcquireSRWLockExclusive(&g_lock); }
static void unlock_read(void) { ReleaseSRWLockShared(&g_lock); }
static void unlock_write(void) { ReleaseSRWLockExclusive(&g_lock); }
#else
#include <pthread.h>
static pthread_rwlock_t g_lock = PTHREAD_RWLOCK_INITIALIZER;
static void lock_read(void) { pthread_rwlock_rdlock(&g_lock); }
static void lock_write(void) { pthread_rwlock_wrlock(&g_lock); }
static void unlock_read(void) { pthread_rwlock_unlock(&g_lock); }
static void unlock_write(void) { pthread_rwlock_unlock(&g_lock); }
#endif

#ifndef PROMENTHUS_VERSION
#define PROMENTHUS_VERSION "0.6.0"
#endif

#define INITIAL_BUCKETS 256
#define MAX_LOAD_FACTOR 2
#define MAX_SERIES 100000
#define INITIAL_POINTS 16

typedef struct series {
    char name[PROMENTHUS_MAX_NAME];
    promenthus_point_t* points;
    int cap;
    int head;
    int count;
    struct series* next;
} series_t;

static series_t** g_buckets = NULL;
static size_t g_bucket_count = 0;
static series_t** g_list = NULL;
static size_t g_count = 0;
static size_t g_list_cap = 0;

static int valid_name(const char* name) {
    return name && name[0] && strlen(name) <= PROMENTHUS_MAX_NAME - 1;
}

static unsigned long hash_name(const char* name) {
    unsigned long h = 2166136261ul;
    while (*name) {
        h ^= (unsigned char)*name++;
        h *= 16777619ul;
    }
    return h;
}

static series_t* find_series(const char* name) {
    if (!g_buckets) return NULL;
    size_t idx = hash_name(name) % g_bucket_count;
    for (series_t* s = g_buckets[idx]; s; s = s->next) {
        if (strcmp(s->name, name) == 0) return s;
    }
    return NULL;
}

static int rehash(size_t new_count) {
    series_t** nb = calloc(new_count, sizeof(series_t*));
    if (!nb) return -1;
    for (size_t i = 0; i < g_bucket_count; i++) {
        series_t* s = g_buckets[i];
        while (s) {
            series_t* next = s->next;
            size_t idx = hash_name(s->name) % new_count;
            s->next = nb[idx];
            nb[idx] = s;
            s = next;
        }
    }
    free(g_buckets);
    g_buckets = nb;
    g_bucket_count = new_count;
    return 0;
}

static int ensure_bucket_capacity(void) {
    if (!g_buckets) return rehash(INITIAL_BUCKETS);
    if (g_count < g_bucket_count * MAX_LOAD_FACTOR) return 0;
    return rehash(g_bucket_count * 2);
}

static series_t* create_series(const char* name) {
    if (g_count >= MAX_SERIES) return NULL;
    if (ensure_bucket_capacity() != 0) return NULL;
    if (g_count == g_list_cap) {
        size_t new_cap = g_list_cap ? g_list_cap * 2 : 64;
        series_t** new_list = realloc(g_list, new_cap * sizeof(series_t*));
        if (!new_list) return NULL;
        g_list = new_list;
        g_list_cap = new_cap;
    }
    series_t* s = calloc(1, sizeof(series_t));
    if (!s) return NULL;
    s->points = calloc(INITIAL_POINTS, sizeof(promenthus_point_t));
    if (!s->points) {
        free(s);
        return NULL;
    }
    s->cap = INITIAL_POINTS;
    size_t len = strlen(name);
    memcpy(s->name, name, len + 1);
    size_t idx = hash_name(s->name) % g_bucket_count;
    s->next = g_buckets[idx];
    g_buckets[idx] = s;
    g_list[g_count++] = s;
    return s;
}

static void series_grow(series_t* s) {
    int new_cap = s->cap * 2;
    if (new_cap > PROMENTHUS_POINTS_PER_SERIES) new_cap = PROMENTHUS_POINTS_PER_SERIES;
    promenthus_point_t* np = calloc(new_cap, sizeof(promenthus_point_t));
    if (!np) return;
    for (int i = 0; i < s->count; i++) {
        np[i] = s->points[(s->head + i) % s->cap];
    }
    free(s->points);
    s->points = np;
    s->cap = new_cap;
    s->head = s->count;
}

static void series_append(series_t* s, double value, long long ts) {
    /* Append in constant time for increasing timestamps. For late arrivals,
       locate the insertion point before growing or evicting anything. */
    int pos = s->count;
    if (pos && ts <= s->points[(s->head + s->cap - 1) % s->cap].ts) {
        int start = (s->head + s->cap - s->count) % s->cap;
        int low = 0;
        while (low < pos) {
            int mid = (low + pos) / 2;
            promenthus_point_t* point = &s->points[(start + mid) % s->cap];
            if (point->ts == ts) {
                point->value = value;
                return;
            }
            if (point->ts < ts) low = mid + 1;
            else pos = mid;
        }
    }
    if (s->count == s->cap && s->cap < PROMENTHUS_POINTS_PER_SERIES) {
        series_grow(s);
    }
    if (pos == 0 && s->count == s->cap) return;
    int dest = s->head;
    for (int i = s->count; i > pos; --i) {
        int prev = (dest + s->cap - 1) % s->cap;
        s->points[dest] = s->points[prev];
        dest = prev;
    }
    s->points[dest].value = value;
    s->points[dest].ts = ts;
    s->head = (s->head + 1) % s->cap;
    if (s->count < s->cap) s->count++;
}

const char* promenthus_version(void) {
    return "promenthus-core " PROMENTHUS_VERSION;
}

int promenthus_ingest_sample(const char* name, double value, long long ts) {
    if (!valid_name(name)) return -1;

    lock_write();
    series_t* s = find_series(name);
    if (!s) s = create_series(name);
    if (!s) {
        unlock_write();
        return -2;
    }
    series_append(s, value, ts);
    unlock_write();
    return 0;
}

int promenthus_ingest_batch(const promenthus_sample_in_t* samples, int count) {
    if (!samples || count <= 0) return -1;
    for (int i = 0; i < count; i++) {
        if (!valid_name(samples[i].name)) return -1;
    }

    lock_write();
    /* Reserve each distinct series once before changing any samples. */
    size_t before = g_count;
    int rc = 0;
    for (int i = 0; i < count; i++) {
        const char* name = samples[i].name;
        if (!find_series(name) && !create_series(name)) {
            /* Reverse creation order also works after rehashing by
               unlinking each entry from its current bucket. */
            while (g_count > before) {
                series_t* s = g_list[--g_count];
                series_t** link = &g_buckets[hash_name(s->name) % g_bucket_count];
                while (*link != s) link = &(*link)->next;
                *link = s->next;
                free(s->points);
                free(s);
            }
            rc = -2;
            break;
        }
    }
    if (rc == 0) {
        for (int i = 0; i < count; i++) {
            series_append(find_series(samples[i].name), samples[i].value, samples[i].ts);
        }
    }
    unlock_write();
    return rc;
}

int promenthus_query_last(const char* name, double* value_out, long long* ts_out) {
    if (!name || (!value_out && !ts_out)) return -1;

    lock_read();
    series_t* s = find_series(name);
    if (!s || s->count == 0) {
        unlock_read();
        return -3;
    }
    int idx = (s->head + s->cap - 1) % s->cap;
    if (value_out) *value_out = s->points[idx].value;
    if (ts_out) *ts_out = s->points[idx].ts;
    unlock_read();
    return 0;
}

int promenthus_query_range(const char* name, promenthus_point_t* out, int max_points) {
    if (!name || !out || max_points <= 0) return -1;

    lock_read();
    series_t* s = find_series(name);
    if (!s) {
        unlock_read();
        return -3;
    }
    int n = s->count < max_points ? s->count : max_points;
    int start = (s->head - n + s->cap) % s->cap;
    for (int i = 0; i < n; i++) {
        out[i] = s->points[(start + i) % s->cap];
    }
    unlock_read();
    return n;
}

int promenthus_series_count(void) {
    lock_read();
    int count = (int)g_count;
    unlock_read();
    return count;
}

int promenthus_series_name(int index, char* out, int out_len) {
    if (!out || out_len <= 0 || index < 0) return -1;

    lock_read();
    if ((size_t)index >= g_count) {
        unlock_read();
        return -3;
    }
    const char* name = g_list[index]->name;
    size_t len = strlen(name);
    size_t max = (size_t)out_len - 1;
    if (len > max) len = max;
    memcpy(out, name, len);
    out[len] = '\0';
    unlock_read();
    return 0;
}
