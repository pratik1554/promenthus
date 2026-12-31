#include "promenthus.h"

#include <dirent.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

/* Linux (/proc + statvfs) implementation of the host and process samplers. */

static pthread_mutex_t g_host_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_proc_lock = PTHREAD_MUTEX_INITIALIZER;

/* ---------- CPU ---------- */

static int g_cpu_initialized = 0;
static unsigned long long g_prev_cpu_total = 0;
static unsigned long long g_prev_cpu_idle = 0;

static double sample_cpu(void) {
    FILE* f = fopen("/proc/stat", "r");
    if (!f) return 0.0;
    double pct = 0.0;
    char line[256];
    if (fgets(line, sizeof(line), f)) {
        unsigned long long user = 0, nice = 0, system = 0, idle = 0;
        unsigned long long iowait = 0, irq = 0, softirq = 0, steal = 0;
        int n = sscanf(
            line, "cpu %llu %llu %llu %llu %llu %llu %llu %llu",
            &user, &nice, &system, &idle, &iowait, &irq, &softirq, &steal
        );
        if (n >= 4) {
            unsigned long long total = user + nice + system + idle + iowait + irq + softirq + steal;
            unsigned long long idle_all = idle + iowait;
            if (g_cpu_initialized) {
                unsigned long long dt = total - g_prev_cpu_total;
                unsigned long long di = idle_all - g_prev_cpu_idle;
                if (dt > 0) {
                    pct = (1.0 - (double)di / (double)dt) * 100.0;
                    if (pct < 0.0) pct = 0.0;
                    if (pct > 100.0) pct = 100.0;
                }
            }
            g_prev_cpu_total = total;
            g_prev_cpu_idle = idle_all;
            g_cpu_initialized = 1;
        }
    }
    fclose(f);
    return pct;
}

/* ---------- Memory ---------- */

static void sample_memory(unsigned long long* total_kb, unsigned long long* used_kb) {
    *total_kb = 0;
    *used_kb = 0;
    FILE* f = fopen("/proc/meminfo", "r");
    if (!f) return;
    unsigned long long mem_total = 0, mem_avail = 0, mem_free = 0;
    char line[256];
    while (fgets(line, sizeof(line), f)) {
        unsigned long long v = 0;
        if (sscanf(line, "MemTotal: %llu kB", &v) == 1) mem_total = v;
        else if (sscanf(line, "MemAvailable: %llu kB", &v) == 1) mem_avail = v;
        else if (sscanf(line, "MemFree: %llu kB", &v) == 1) mem_free = v;
    }
    fclose(f);
    if (mem_avail == 0) mem_avail = mem_free;
    *total_kb = mem_total;
    *used_kb = mem_total > mem_avail ? mem_total - mem_avail : 0;
}

/* ---------- Disk I/O ---------- */

#define MAX_DEVICES 64
#define MAX_DEVNAME 32

static int g_disk_initialized = 0;
static struct timespec g_prev_disk_ts;
static unsigned long long g_prev_rd_ops = 0, g_prev_rd_sectors = 0;
static unsigned long long g_prev_wr_ops = 0, g_prev_wr_sectors = 0;

static int is_whole_disk_name(const char* name) {
    static const char* skip_prefixes[] = {"loop", "ram", "zram", "sr", "fd", "dm-", "md"};
    size_t count = sizeof(skip_prefixes) / sizeof(skip_prefixes[0]);
    for (size_t i = 0; i < count; i++) {
        if (strncmp(name, skip_prefixes[i], strlen(skip_prefixes[i])) == 0) return 0;
    }
    return 1;
}

static int list_block_devices(char names[][MAX_DEVNAME], int max) {
    int n = 0;
    DIR* d = opendir("/sys/block");
    if (!d) return 0;
    struct dirent* ent;
    while ((ent = readdir(d)) != NULL && n < max) {
        if (ent->d_name[0] == '.') continue;
        if (!is_whole_disk_name(ent->d_name)) continue;
        strncpy(names[n], ent->d_name, MAX_DEVNAME - 1);
        names[n][MAX_DEVNAME - 1] = '\0';
        n++;
    }
    closedir(d);
    return n;
}

static int name_in_list(char names[][MAX_DEVNAME], int n, const char* name) {
    for (int i = 0; i < n; i++) {
        if (strcmp(names[i], name) == 0) return 1;
    }
    return 0;
}

static void read_disk_totals(
    unsigned long long* rd_ops, unsigned long long* rd_sectors,
    unsigned long long* wr_ops, unsigned long long* wr_sectors
) {
    *rd_ops = 0;
    *rd_sectors = 0;
    *wr_ops = 0;
    *wr_sectors = 0;
    char devs[MAX_DEVICES][MAX_DEVNAME];
    int ndev = list_block_devices(devs, MAX_DEVICES);
    FILE* f = fopen("/proc/diskstats", "r");
    if (!f) return;
    char line[512];
    while (fgets(line, sizeof(line), f)) {
        char name[MAX_DEVNAME];
        unsigned long long r_ops = 0, r_sec = 0, w_ops = 0, w_sec = 0;
        int n = sscanf(
            line, "%*u %*u %31s %llu %*u %llu %*u %llu %*u %llu",
            name, &r_ops, &r_sec, &w_ops, &w_sec
        );
        if (n != 5) continue;
        if (ndev > 0) {
            if (!name_in_list(devs, ndev, name)) continue;
        } else if (!is_whole_disk_name(name)) {
            continue;
        }
        *rd_ops += r_ops;
        *rd_sectors += r_sec;
        *wr_ops += w_ops;
        *wr_sectors += w_sec;
    }
    fclose(f);
}

static void sample_disk_rates(double* read_bps, double* write_bps, double* read_iops, double* write_iops) {
    *read_bps = 0.0;
    *write_bps = 0.0;
    *read_iops = 0.0;
    *write_iops = 0.0;
    unsigned long long rd_ops, rd_sectors, wr_ops, wr_sectors;
    read_disk_totals(&rd_ops, &rd_sectors, &wr_ops, &wr_sectors);

    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    if (g_disk_initialized) {
        double dt = (double)(now.tv_sec - g_prev_disk_ts.tv_sec) +
                    (double)(now.tv_nsec - g_prev_disk_ts.tv_nsec) / 1e9;
        if (dt > 0.01) {
            unsigned long long d_rs = rd_sectors >= g_prev_rd_sectors ? rd_sectors - g_prev_rd_sectors : 0;
            unsigned long long d_ws = wr_sectors >= g_prev_wr_sectors ? wr_sectors - g_prev_wr_sectors : 0;
            unsigned long long d_ro = rd_ops >= g_prev_rd_ops ? rd_ops - g_prev_rd_ops : 0;
            unsigned long long d_wo = wr_ops >= g_prev_wr_ops ? wr_ops - g_prev_wr_ops : 0;
            *read_bps = (double)d_rs * 512.0 / dt;
            *write_bps = (double)d_ws * 512.0 / dt;
            *read_iops = (double)d_ro / dt;
            *write_iops = (double)d_wo / dt;
        }
    }
    g_prev_disk_ts = now;
    g_prev_rd_ops = rd_ops;
    g_prev_rd_sectors = rd_sectors;
    g_prev_wr_ops = wr_ops;
    g_prev_wr_sectors = wr_sectors;
    g_disk_initialized = 1;
}

/* ---------- Host stats ---------- */

static int g_net_initialized = 0;
static struct timespec g_prev_net_ts;
static unsigned long long g_prev_net_rx = 0, g_prev_net_tx = 0;

static void sample_net_rates(double* rx_bps, double* tx_bps) {
    *rx_bps = 0.0;
    *tx_bps = 0.0;
    unsigned long long rx_total = 0, tx_total = 0;
    FILE* f = fopen("/proc/net/dev", "r");
    if (f) {
        char line[512];
        while (fgets(line, sizeof(line), f)) {
            char* colon = strchr(line, ':');
            if (!colon) continue;
            *colon = '\0';
            const char* ifname = line;
            while (*ifname == ' ') ifname++;
            if (strcmp(ifname, "lo") == 0) continue;
            unsigned long long rx = 0, tx = 0;
            if (sscanf(colon + 1, "%llu %*llu %*llu %*llu %*llu %*llu %*llu %*llu %llu", &rx, &tx) == 2) {
                rx_total += rx;
                tx_total += tx;
            }
        }
        fclose(f);
    }
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    if (g_net_initialized) {
        double dt = (double)(now.tv_sec - g_prev_net_ts.tv_sec) +
                    (double)(now.tv_nsec - g_prev_net_ts.tv_nsec) / 1e9;
        if (dt > 0.01) {
            unsigned long long drx = rx_total >= g_prev_net_rx ? rx_total - g_prev_net_rx : 0;
            unsigned long long dtx = tx_total >= g_prev_net_tx ? tx_total - g_prev_net_tx : 0;
            *rx_bps = (double)drx / dt;
            *tx_bps = (double)dtx / dt;
        }
    }
    g_prev_net_ts = now;
    g_prev_net_rx = rx_total;
    g_prev_net_tx = tx_total;
    g_net_initialized = 1;
}

int promenthus_host_stats(promenthus_host_stats_t* out) {
    if (!out) return -1;
    pthread_mutex_lock(&g_host_lock);
    memset(out, 0, sizeof(*out));

    out->cpu_percent = sample_cpu();

    unsigned long long total_kb = 0, used_kb = 0;
    sample_memory(&total_kb, &used_kb);
    out->mem_total_bytes = total_kb * 1024ULL;
    out->mem_used_bytes = used_kb * 1024ULL;
    if (total_kb > 0) {
        out->mem_percent = (double)used_kb / (double)total_kb * 100.0;
    }

    const char* disk_path = getenv("PROMENTHUS_DISK_PATH");
    if (!disk_path || !disk_path[0]) disk_path = "/";
    struct statvfs vfs;
    if (statvfs(disk_path, &vfs) == 0) {
        unsigned long long total = (unsigned long long)vfs.f_blocks * (unsigned long long)vfs.f_frsize;
        unsigned long long freeb = (unsigned long long)vfs.f_bfree * (unsigned long long)vfs.f_frsize;
        out->disk_total_bytes = total;
        if (total >= freeb) out->disk_used_bytes = total - freeb;
        if (total > 0) {
            out->disk_percent = (double)out->disk_used_bytes / (double)total * 100.0;
        }
    }

    sample_disk_rates(&out->disk_read_bps, &out->disk_write_bps, &out->disk_read_iops, &out->disk_write_iops);
    sample_net_rates(&out->net_rx_bps, &out->net_tx_bps);

    out->sampled_at = (long long)time(NULL);
    pthread_mutex_unlock(&g_host_lock);
    return 0;
}

/* ---------- Top processes ---------- */

#define PROC_PREV 2048
#define PROC_SLOTS 1024

typedef struct {
    int pid;
    unsigned long long ticks;
    unsigned long long wall_ms;
} proc_prev_t;

typedef struct {
    char name[64];
    int pid;
    double cpu;
    unsigned long long mem;
} proc_item_t;

static proc_prev_t g_prev_a[PROC_PREV];
static proc_prev_t g_prev_b[PROC_PREV];
static proc_prev_t* g_prev = g_prev_a;
static proc_prev_t* g_next = g_prev_b;
static int g_prev_n = 0;

static unsigned long long now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (unsigned long long)ts.tv_sec * 1000ULL + (unsigned long long)ts.tv_nsec / 1000000ULL;
}

static int read_proc_stat(int pid, unsigned long long* cpu_ticks, unsigned long long* rss_bytes) {
    char path[64];
    char buf[1024];
    snprintf(path, sizeof(path), "/proc/%d/stat", pid);
    FILE* f = fopen(path, "r");
    if (!f) return -1;
    size_t n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    buf[n] = '\0';
    char* close_paren = strrchr(buf, ')');
    if (!close_paren) return -1;
    char state = 0;
    unsigned long long utime = 0, stime = 0;
    /* after ")": state ppid pgrp session tty_nr tpgid flags minflt cminflt majflt cmajflt utime stime */
    if (sscanf(
            close_paren + 1,
            " %c %*d %*d %*d %*d %*d %*u %*u %*u %*u %*u %llu %llu",
            &state, &utime, &stime
        ) < 3) {
        return -1;
    }
    *cpu_ticks = utime + stime;

    *rss_bytes = 0;
    snprintf(path, sizeof(path), "/proc/%d/statm", pid);
    f = fopen(path, "r");
    if (f) {
        unsigned long size = 0, resident = 0;
        if (fscanf(f, "%lu %lu", &size, &resident) == 2) {
            *rss_bytes = (unsigned long long)resident * (unsigned long long)sysconf(_SC_PAGESIZE);
        }
        fclose(f);
    }
    return 0;
}

int promenthus_top_processes(promenthus_process_info_t* out, int max_count, int sort_by_memory) {
    if (!out || max_count <= 0) return -1;
    if (max_count > 64) max_count = 64;

    pthread_mutex_lock(&g_proc_lock);
    long cores = sysconf(_SC_NPROCESSORS_ONLN);
    if (cores < 1) cores = 1;
    long hz = sysconf(_SC_CLK_TCK);
    if (hz < 1) hz = 100;
    unsigned long long wall = now_ms();

    static proc_item_t items[PROC_SLOTS];
    int n = 0;
    int next_n = 0;
    DIR* d = opendir("/proc");
    if (!d) {
        pthread_mutex_unlock(&g_proc_lock);
        return -4;
    }
    struct dirent* ent;
    while ((ent = readdir(d)) != NULL && n < PROC_SLOTS) {
        int pid = atoi(ent->d_name);
        if (pid <= 0) continue;
        unsigned long long ticks = 0, rss = 0;
        if (read_proc_stat(pid, &ticks, &rss) != 0) continue;

        char name[64];
        name[0] = '\0';
        char path[64];
        snprintf(path, sizeof(path), "/proc/%d/comm", pid);
        FILE* cf = fopen(path, "r");
        if (cf) {
            if (fgets(name, sizeof(name), cf)) {
                size_t len = strlen(name);
                while (len > 0 && (name[len - 1] == '\n' || name[len - 1] == '\r')) name[--len] = '\0';
            }
            fclose(cf);
        }
        if (name[0] == '\0') snprintf(name, sizeof(name), "pid-%d", pid);

        double cpu_pct = 0.0;
        for (int i = 0; i < g_prev_n; i++) {
            if (g_prev[i].pid == pid) {
                if (g_prev[i].wall_ms > 0 && wall > g_prev[i].wall_ms && ticks >= g_prev[i].ticks) {
                    double d_cpu = (double)(ticks - g_prev[i].ticks) / (double)hz;
                    double d_wall = (double)(wall - g_prev[i].wall_ms) / 1000.0;
                    cpu_pct = d_cpu / (d_wall * (double)cores) * 100.0;
                    if (cpu_pct < 0.0) cpu_pct = 0.0;
                    if (cpu_pct > 100.0) cpu_pct = 100.0;
                }
                break;
            }
        }
        if (next_n < PROC_PREV) {
            g_next[next_n].pid = pid;
            g_next[next_n].ticks = ticks;
            g_next[next_n].wall_ms = wall;
            next_n++;
        }

        proc_item_t* it = &items[n++];
        strncpy(it->name, name, sizeof(it->name) - 1);
        it->name[sizeof(it->name) - 1] = '\0';
        it->pid = pid;
        it->cpu = cpu_pct;
        it->mem = rss;
    }
    closedir(d);
    {
        proc_prev_t* swap = g_prev;
        g_prev = g_next;
        g_next = swap;
        g_prev_n = next_n;
    }

    int take = max_count < n ? max_count : n;
    for (int i = 0; i < take; i++) {
        int best = i;
        for (int j = i + 1; j < n; j++) {
            int better = sort_by_memory ? (items[j].mem > items[best].mem)
                                        : (items[j].cpu > items[best].cpu);
            if (better) best = j;
        }
        if (best != i) {
            proc_item_t tmp = items[i];
            items[i] = items[best];
            items[best] = tmp;
        }
        promenthus_process_info_t* o = &out[i];
        memset(o, 0, sizeof(*o));
        strncpy(o->name, items[i].name, sizeof(o->name) - 1);
        o->pid = (unsigned int)items[i].pid;
        o->cpu_percent = items[i].cpu;
        o->mem_bytes = items[i].mem;
    }
    pthread_mutex_unlock(&g_proc_lock);
    return take;
}
