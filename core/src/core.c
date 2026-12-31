#include "promenthus.h"

#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
typedef SRWLOCK shard_lock_t;
static void lock_r(shard_lock_t* l) { AcquireSRWLockShared(l); }
static void lock_w(shard_lock_t* l) { AcquireSRWLockExclusive(l); }
static void unlock_r(shard_lock_t* l) { ReleaseSRWLockShared(l); }
static void unlock_w(shard_lock_t* l) { ReleaseSRWLockExclusive(l); }
#else
#include <pthread.h>
typedef pthread_rwlock_t shard_lock_t;
static void lock_r(shard_lock_t* l) { pthread_rwlock_rdlock(l); }
static void lock_w(shard_lock_t* l) { pthread_rwlock_wrlock(l); }
static void unlock_r(shard_lock_t* l) { pthread_rwlock_unlock(l); }
static void unlock_w(shard_lock_t* l) { pthread_rwlock_unlock(l); }
#endif

#ifndef PROMENTHUS_VERSION
#define PROMENTHUS_VERSION "0.9.0"
#endif

#define NUM_SHARDS 64
#define SHARD_INITIAL_BUCKETS 16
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

typedef struct shard {
    series_t** buckets;
    size_t bucket_count;
    series_t** list;
    size_t count;
    size_t list_cap;
    shard_lock_t lock;
} shard_t;

/* Lock hierarchy (never reversed): shard lock -> all_lock. Series pointers are never freed
   outside rollback/destroy, so cached pointers remain valid across unlock windows. */
typedef struct promenthus_core promenthus_core_t;
struct promenthus_core {
    shard_t shards[NUM_SHARDS];
    long series_total;
    shard_lock_t all_lock;
    series_t** all_list; /* creation-order index, locked only on series create/rollback */
    size_t all_count;
    size_t all_cap;
};

/* Zero-initialized locks are valid initializers on SRWLOCK and glibc pthread_rwlock_t. */
static promenthus_core_t g_default_core;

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

static int shard_index_for_name(const char* name) {
    return (int)(hash_name(name) % NUM_SHARDS);
}

static series_t* find_in_shard(shard_t* sh, const char* name) {
    if (!sh->buckets) return NULL;
    size_t idx = hash_name(name) % sh->bucket_count;
    for (series_t* s = sh->buckets[idx]; s; s = s->next) {
        if (strcmp(s->name, name) == 0) return s;
    }
    return NULL;
}

static int rehash_shard(shard_t* sh, size_t new_count) {
    series_t** nb = calloc(new_count, sizeof(series_t*));
    if (!nb) return -1;
    for (size_t i = 0; i < sh->bucket_count; i++) {
        series_t* s = sh->buckets[i];
        while (s) {
            series_t* next = s->next;
            size_t idx = hash_name(s->name) % new_count;
            s->next = nb[idx];
            nb[idx] = s;
            s = next;
        }
    }
    free(sh->buckets);
    sh->buckets = nb;
    sh->bucket_count = new_count;
    return 0;
}

static series_t* create_in_shard(shard_t* sh, promenthus_core_t* core, const char* name) {
    long prev = __atomic_add_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
    if (prev > MAX_SERIES) {
        __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
        return NULL;
    }
    if (!sh->buckets) {
        if (rehash_shard(sh, SHARD_INITIAL_BUCKETS) != 0) {
            __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
            return NULL;
        }
    } else if (sh->count >= sh->bucket_count * MAX_LOAD_FACTOR) {
        if (rehash_shard(sh, sh->bucket_count * 2) != 0) {
            __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
            return NULL;
        }
    }
    if (sh->count == sh->list_cap) {
        size_t new_cap = sh->list_cap ? sh->list_cap * 2 : 64;
        series_t** nl = realloc(sh->list, new_cap * sizeof(series_t*));
        if (!nl) {
            __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
            return NULL;
        }
        sh->list = nl;
        sh->list_cap = new_cap;
    }
    lock_w(&core->all_lock);
    if (core->all_count == core->all_cap) {
        size_t new_cap = core->all_cap ? core->all_cap * 2 : 256;
        series_t** nl = realloc(core->all_list, new_cap * sizeof(series_t*));
        if (!nl) {
            unlock_w(&core->all_lock);
            __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
            return NULL;
        }
        core->all_list = nl;
        core->all_cap = new_cap;
    }
    series_t* s = calloc(1, sizeof(series_t));
    if (!s) {
        unlock_w(&core->all_lock);
        __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
        return NULL;
    }
    s->points = calloc(INITIAL_POINTS, sizeof(promenthus_point_t));
    if (!s->points) {
        free(s);
        unlock_w(&core->all_lock);
        __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
        return NULL;
    }
    s->cap = INITIAL_POINTS;
    size_t len = strlen(name);
    memcpy(s->name, name, len + 1);
    size_t idx = hash_name(s->name) % sh->bucket_count;
    s->next = sh->buckets[idx];
    sh->buckets[idx] = s;
    sh->list[sh->count++] = s;
    core->all_list[core->all_count++] = s;
    unlock_w(&core->all_lock);
    return s;
}

/* Caller holds shard lock (shard -> all_lock). */
static void destroy_in_shard(shard_t* sh, promenthus_core_t* core, series_t* s) {
    lock_w(&core->all_lock);
    for (size_t i = 0; i < core->all_count; i++) {
        if (core->all_list[i] == s) {
            memmove(&core->all_list[i], &core->all_list[i + 1], (core->all_count - i - 1) * sizeof(series_t*));
            core->all_count--;
            break;
        }
    }
    unlock_w(&core->all_lock);

    size_t idx = hash_name(s->name) % sh->bucket_count;
    series_t** link = &sh->buckets[idx];
    while (*link && *link != s) link = &(*link)->next;
    if (*link == s) *link = s->next;
    size_t i = 0;
    while (i < sh->count && sh->list[i] != s) i++;
    if (i < sh->count) {
        sh->list[i] = sh->list[sh->count - 1];
        sh->count--;
    }
    free(s->points);
    free(s);
    __atomic_sub_fetch(&core->series_total, 1, __ATOMIC_RELAXED);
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
    /* O(1) tail append for increasing timestamps; sorted insertion via binary search for late arrivals. */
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

int promenthus_ctx_ingest_sample(promenthus_ctx_t* ctx, const char* name, double value, long long ts) {
    if (!ctx || !valid_name(name)) return -1;
    int si = shard_index_for_name(name);
    shard_t* sh = &ctx->shards[si];

    lock_w(&sh->lock);
    series_t* s = find_in_shard(sh, name);
    if (!s) s = create_in_shard(sh, ctx, name);
    if (!s) {
        unlock_w(&sh->lock);
        return -2;
    }
    series_append(s, value, ts);
    unlock_w(&sh->lock);
    return 0;
}

int promenthus_ctx_ingest_batch(promenthus_ctx_t* ctx, const promenthus_sample_in_t* samples, int count) {
    if (!ctx || !samples || count <= 0) return -1;
    for (int i = 0; i < count; i++) {
        if (!valid_name(samples[i].name)) return -1;
    }

    int* shard_of = (int*)malloc(sizeof(int) * (size_t)count);
    series_t** resolved = (series_t**)malloc(sizeof(series_t*) * (size_t)count);
    int* grouped = (int*)malloc(sizeof(int) * (size_t)count);
    if (!shard_of || !resolved || !grouped) {
        free(shard_of);
        free(resolved);
        free(grouped);
        return -2;
    }
    for (int i = 0; i < count; i++) shard_of[i] = shard_index_for_name(samples[i].name);

    struct created_item { int shard; series_t* s; }* created = (struct created_item*)malloc(sizeof(struct created_item) * (size_t)count);
    if (!created) {
        free(shard_of);
        free(resolved);
        free(grouped);
        return -2;
    }
    int created_n = 0;
    int rc = 0;

    /* Counting sort input indices by shard BEFORE locking — keeps work under shard locks minimal. */
    int shard_counts[NUM_SHARDS] = {0};
    int offsets[NUM_SHARDS];
    for (int i = 0; i < count; i++) shard_counts[shard_of[i]]++;
    int acc = 0;
    for (int si = 0; si < NUM_SHARDS; si++) {
        offsets[si] = acc;
        acc += shard_counts[si];
    }
    int fill[NUM_SHARDS];
    for (int si = 0; si < NUM_SHARDS; si++) fill[si] = offsets[si];
    for (int i = 0; i < count; i++) grouped[fill[shard_of[i]]++] = i;

    /* Pass 1: resolve/create only this shard's slice (grouped), caching pointers. */
    for (int si = 0; si < NUM_SHARDS && rc == 0; si++) {
        if (shard_counts[si] == 0) continue;
        shard_t* sh = &ctx->shards[si];
        int start = offsets[si];
        int end = start + shard_counts[si];
        lock_w(&sh->lock);
        for (int j = start; j < end; j++) {
            int idx = grouped[j];
            series_t* s = find_in_shard(sh, samples[idx].name);
            if (!s) {
                s = create_in_shard(sh, ctx, samples[idx].name);
                if (!s) {
                    rc = -2;
                    break;
                }
                created[created_n].shard = si;
                created[created_n].s = s;
                created_n++;
            }
            resolved[idx] = s;
        }
        unlock_w(&sh->lock);
    }

    if (rc != 0) {
        /* Atomic rollback: unlink and free every series created by this failed batch. */
        for (int k = created_n - 1; k >= 0; k--) {
            int si = created[k].shard;
            shard_t* sh = &ctx->shards[si];
            lock_w(&sh->lock);
            destroy_in_shard(sh, ctx, created[k].s);
            unlock_w(&sh->lock);
        }
        free(created);
        free(shard_of);
        free(resolved);
        free(grouped);
        return rc;
    }
    free(created);

    /* Pass 2: one exclusive lock per shard, appending to cached pointers (no find_series repeat). */
    for (int si = 0; si < NUM_SHARDS; si++) {
        if (shard_counts[si] == 0) continue;
        shard_t* sh = &ctx->shards[si];
        lock_w(&sh->lock);
        int start = offsets[si];
        for (int j = start; j < start + shard_counts[si]; j++) {
            int idx = grouped[j];
            series_append(resolved[idx], samples[idx].value, samples[idx].ts);
        }
        unlock_w(&sh->lock);
    }

    free(shard_of);
    free(resolved);
    free(grouped);
    return 0;
}

int promenthus_ctx_query_last(promenthus_ctx_t* ctx, const char* name, double* value_out, long long* ts_out) {
    if (!ctx || !name || (!value_out && !ts_out)) return -1;
    shard_t* sh = &ctx->shards[shard_index_for_name(name)];
    lock_r(&sh->lock);
    series_t* s = find_in_shard(sh, name);
    if (!s || s->count == 0) {
        unlock_r(&sh->lock);
        return -3;
    }
    int idx = (s->head + s->cap - 1) % s->cap;
    if (value_out) *value_out = s->points[idx].value;
    if (ts_out) *ts_out = s->points[idx].ts;
    unlock_r(&sh->lock);
    return 0;
}

int promenthus_ctx_query_range(promenthus_ctx_t* ctx, const char* name, promenthus_point_t* out, int max_points) {
    if (!ctx || !name || !out || max_points <= 0) return -1;
    shard_t* sh = &ctx->shards[shard_index_for_name(name)];
    lock_r(&sh->lock);
    series_t* s = find_in_shard(sh, name);
    if (!s) {
        unlock_r(&sh->lock);
        return -3;
    }
    int n = s->count < max_points ? s->count : max_points;
    int start = (s->head - n + s->cap) % s->cap;
    for (int i = 0; i < n; i++) {
        out[i] = s->points[(start + i) % s->cap];
    }
    unlock_r(&sh->lock);
    return n;
}

int promenthus_ctx_series_count(promenthus_ctx_t* ctx) {
    if (!ctx) return 0;
    /* Read all_count under all_lock so series_count() is always consistent with all_list[] indexing. */
    lock_r(&ctx->all_lock);
    int count = (int)ctx->all_count;
    unlock_r(&ctx->all_lock);
    return count;
}

int promenthus_ctx_series_name(promenthus_ctx_t* ctx, int index, char* out, int out_len) {
    if (!ctx || !out || out_len <= 0 || index < 0) return -1;
    lock_r(&ctx->all_lock);
    if ((size_t)index >= ctx->all_count) {
        unlock_r(&ctx->all_lock);
        return -3;
    }
    const char* name = ctx->all_list[index]->name;
    size_t len = strlen(name);
    size_t max = (size_t)out_len - 1;
    if (len > max) len = max;
    memcpy(out, name, len);
    out[len] = '\0';
    unlock_r(&ctx->all_lock);
    return 0;
}

promenthus_ctx_t* promenthus_create(void) {
    promenthus_core_t* core = (promenthus_core_t*)calloc(1, sizeof(promenthus_core_t));
    if (!core) return NULL;
#ifdef _WIN32
    InitializeSRWLock(&core->all_lock);
    for (int i = 0; i < NUM_SHARDS; i++) InitializeSRWLock(&core->shards[i].lock);
#else
    pthread_rwlock_init(&core->all_lock, NULL);
    for (int i = 0; i < NUM_SHARDS; i++) pthread_rwlock_init(&core->shards[i].lock, NULL);
#endif
    return (promenthus_ctx_t*)core;
}

void promenthus_destroy(promenthus_ctx_t* handle) {
    if (!handle) return;
    promenthus_core_t* ctx = (promenthus_core_t*)handle;
    for (size_t i = 0; i < ctx->all_count; i++) {
        free(ctx->all_list[i]->points);
        free(ctx->all_list[i]);
    }
    free(ctx->all_list);
    for (int si = 0; si < NUM_SHARDS; si++) {
        free(ctx->shards[si].buckets);
        free(ctx->shards[si].list);
    }
#ifndef _WIN32
    pthread_rwlock_destroy(&ctx->all_lock);
    for (int i = 0; i < NUM_SHARDS; i++) pthread_rwlock_destroy(&ctx->shards[i].lock);
#endif
    free(ctx);
}

/* Default shared instance used by the original global C ABI. */

int promenthus_ingest_sample(const char* name, double value, long long ts) {
    return promenthus_ctx_ingest_sample(&g_default_core, name, value, ts);
}

int promenthus_ingest_batch(const promenthus_sample_in_t* samples, int count) {
    return promenthus_ctx_ingest_batch(&g_default_core, samples, count);
}

int promenthus_query_last(const char* name, double* value_out, long long* ts_out) {
    return promenthus_ctx_query_last(&g_default_core, name, value_out, ts_out);
}

int promenthus_query_range(const char* name, promenthus_point_t* out, int max_points) {
    return promenthus_ctx_query_range(&g_default_core, name, out, max_points);
}

int promenthus_series_count(void) {
    return promenthus_ctx_series_count(&g_default_core);
}

int promenthus_series_name(int index, char* out, int out_len) {
    return promenthus_ctx_series_name(&g_default_core, index, out, out_len);
}

const char* promenthus_version(void) {
    return "promenthus-core " PROMENTHUS_VERSION;
}
