#include "promenthus.h"

#include <string.h>

#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <iphlpapi.h>
#include <netioapi.h>
#include <psapi.h>
#include <pdh.h>
#include <pdhmsg.h>
#include <tlhelp32.h>
#include <time.h>

static SRWLOCK g_host_lock = SRWLOCK_INIT;

static int g_cpu_initialized = 0;
static ULARGE_INTEGER g_prev_idle;
static ULARGE_INTEGER g_prev_kernel;
static ULARGE_INTEGER g_prev_user;

static int g_pdh_initialized = 0;
static PDH_HQUERY g_query = NULL;
static PDH_HCOUNTER g_c_read_bps = NULL;
static PDH_HCOUNTER g_c_write_bps = NULL;
static PDH_HCOUNTER g_c_read_iops = NULL;
static PDH_HCOUNTER g_c_write_iops = NULL;
static int g_pdh_samples = 0;

static void init_pdh(void) {
    if (g_pdh_initialized) return;
    g_pdh_initialized = 1;
    if (PdhOpenQueryW(NULL, 0, &g_query) != ERROR_SUCCESS) {
        g_query = NULL;
        return;
    }
    PdhAddEnglishCounterW(g_query, L"\\PhysicalDisk(_Total)\\Disk Read Bytes/sec", 0, &g_c_read_bps);
    PdhAddEnglishCounterW(g_query, L"\\PhysicalDisk(_Total)\\Disk Write Bytes/sec", 0, &g_c_write_bps);
    PdhAddEnglishCounterW(g_query, L"\\PhysicalDisk(_Total)\\Disk Reads/sec", 0, &g_c_read_iops);
    PdhAddEnglishCounterW(g_query, L"\\PhysicalDisk(_Total)\\Disk Writes/sec", 0, &g_c_write_iops);
}

static double read_counter(PDH_HCOUNTER counter) {
    if (!counter) return 0.0;
    PDH_FMT_COUNTERVALUE value;
    if (PdhGetFormattedCounterValue(counter, PDH_FMT_DOUBLE, NULL, &value) != ERROR_SUCCESS) {
        return 0.0;
    }
    if (value.CStatus != PDH_CSTATUS_VALID_DATA && value.CStatus != PDH_CSTATUS_NEW_DATA) {
        return 0.0;
    }
    return value.doubleValue;
}

static double sample_cpu(void) {
    FILETIME ft_idle, ft_kernel, ft_user;
    if (!GetSystemTimes(&ft_idle, &ft_kernel, &ft_user)) return 0.0;

    ULARGE_INTEGER idle, kernel, user;
    idle.LowPart = ft_idle.dwLowDateTime;
    idle.HighPart = ft_idle.dwHighDateTime;
    kernel.LowPart = ft_kernel.dwLowDateTime;
    kernel.HighPart = ft_kernel.dwHighDateTime;
    user.LowPart = ft_user.dwLowDateTime;
    user.HighPart = ft_user.dwHighDateTime;

    double pct = 0.0;
    if (g_cpu_initialized) {
        ULONGLONG idle_delta = idle.QuadPart - g_prev_idle.QuadPart;
        ULONGLONG kernel_delta = kernel.QuadPart - g_prev_kernel.QuadPart;
        ULONGLONG user_delta = user.QuadPart - g_prev_user.QuadPart;
        ULONGLONG total = kernel_delta + user_delta;
        if (total > 0) {
            pct = (1.0 - (double)idle_delta / (double)total) * 100.0;
            if (pct < 0.0) pct = 0.0;
            if (pct > 100.0) pct = 100.0;
        }
    }
    g_prev_idle = idle;
    g_prev_kernel = kernel;
    g_prev_user = user;
    g_cpu_initialized = 1;
    return pct;
}

static int g_net_initialized = 0;
static ULONGLONG g_prev_net_ms = 0;
static unsigned long long g_prev_net_rx = 0, g_prev_net_tx = 0;

static void sample_net_rates(double* rx_bps, double* tx_bps) {
    *rx_bps = 0.0;
    *tx_bps = 0.0;
    MIB_IF_TABLE2* table = NULL;
    unsigned long long rx = 0, tx = 0;
    if (GetIfTable2(&table) == NO_ERROR && table) {
        for (ULONG i = 0; i < table->NumEntries; i++) {
            const MIB_IF_ROW2* row = &table->Table[i];
            if (row->Type == IF_TYPE_SOFTWARE_LOOPBACK) continue;
            rx += row->InOctets;
            tx += row->OutOctets;
        }
        FreeMibTable(table);
    }
    ULONGLONG now_ms = GetTickCount64();
    if (g_net_initialized && now_ms > g_prev_net_ms) {
        double dt = (double)(now_ms - g_prev_net_ms) / 1000.0;
        unsigned long long drx = rx >= g_prev_net_rx ? rx - g_prev_net_rx : 0;
        unsigned long long dtx = tx >= g_prev_net_tx ? tx - g_prev_net_tx : 0;
        *rx_bps = (double)drx / dt;
        *tx_bps = (double)dtx / dt;
    }
    g_prev_net_ms = now_ms;
    g_prev_net_rx = rx;
    g_prev_net_tx = tx;
    g_net_initialized = 1;
}

static const wchar_t* disk_root_w(void) {
    static wchar_t wpath[MAX_PATH] = L"C:\\";
    static int init = 0;
    if (!init) {
        char envbuf[MAX_PATH];
        DWORD n = GetEnvironmentVariableA("PROMENTHUS_DISK_PATH", envbuf, sizeof(envbuf));
        if (n > 0 && n < sizeof(envbuf)) {
            MultiByteToWideChar(CP_UTF8, 0, envbuf, -1, wpath, MAX_PATH);
            wpath[MAX_PATH - 1] = L'\0';
        }
        init = 1;
    }
    return wpath;
}

int promenthus_host_stats(promenthus_host_stats_t* out) {
    if (!out) return -1;

    AcquireSRWLockExclusive(&g_host_lock);
    memset(out, 0, sizeof(*out));

    out->cpu_percent = sample_cpu();

    MEMORYSTATUSEX mem;
    mem.dwLength = sizeof(mem);
    if (GlobalMemoryStatusEx(&mem)) {
        out->mem_total_bytes = mem.ullTotalPhys;
        out->mem_used_bytes = mem.ullTotalPhys - mem.ullAvailPhys;
        if (mem.ullTotalPhys) {
            out->mem_percent = (double)out->mem_used_bytes / (double)mem.ullTotalPhys * 100.0;
        }
    }

    ULARGE_INTEGER free_avail, total, free_total;
    if (GetDiskFreeSpaceExW(disk_root_w(), &free_avail, &total, &free_total)) {
        out->disk_total_bytes = total.QuadPart;
        out->disk_used_bytes = total.QuadPart - free_total.QuadPart;
        if (total.QuadPart) {
            out->disk_percent = (double)out->disk_used_bytes / (double)total.QuadPart * 100.0;
        }
    }

    init_pdh();
    if (g_query) {
        PdhCollectQueryData(g_query);
        g_pdh_samples++;
        if (g_pdh_samples >= 2) {
            out->disk_read_bps = read_counter(g_c_read_bps);
            out->disk_write_bps = read_counter(g_c_write_bps);
            out->disk_read_iops = read_counter(g_c_read_iops);
            out->disk_write_iops = read_counter(g_c_write_iops);
        }
    }
    sample_net_rates(&out->net_rx_bps, &out->net_tx_bps);

    out->sampled_at = (long long)time(NULL);
    ReleaseSRWLockExclusive(&g_host_lock);
    return 0;
}

#define PROC_SLOTS 1024
#define PROC_PREV 2048

typedef struct {
    DWORD pid;
    ULONGLONG cpu_100ns;
    ULONGLONG wall_ms;
} proc_prev_t;

typedef struct {
    char name[64];
    DWORD pid;
    double cpu;
    unsigned long long mem;
} proc_item_t;

static proc_prev_t g_prev_a[PROC_PREV];
static proc_prev_t g_prev_b[PROC_PREV];
static proc_prev_t* g_prev = g_prev_a;
static proc_prev_t* g_next = g_prev_b;
static int g_prev_n = 0;
static SRWLOCK g_proc_lock = SRWLOCK_INIT;

int promenthus_top_processes(promenthus_process_info_t* out, int max_count, int sort_by_memory) {
    if (!out || max_count <= 0) return -1;
    if (max_count > 64) max_count = 64;

    AcquireSRWLockExclusive(&g_proc_lock);

    SYSTEM_INFO si;
    GetSystemInfo(&si);
    unsigned cores = si.dwNumberOfProcessors ? si.dwNumberOfProcessors : 1;
    ULONGLONG now_ms = GetTickCount64();

    static proc_item_t items[PROC_SLOTS];
    int n = 0;
    int next_n = 0;

    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) {
        ReleaseSRWLockExclusive(&g_proc_lock);
        return -4;
    }
    PROCESSENTRY32W pe;
    pe.dwSize = sizeof(pe);
    if (Process32FirstW(snap, &pe)) {
        do {
            HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pe.th32ProcessID);
            if (!h) continue;

            ULONGLONG cpu_100ns = 0;
            FILETIME ct, et, kt, ut;
            if (GetProcessTimes(h, &ct, &et, &kt, &ut)) {
                ULARGE_INTEGER k, u;
                k.LowPart = kt.dwLowDateTime;
                k.HighPart = kt.dwHighDateTime;
                u.LowPart = ut.dwLowDateTime;
                u.HighPart = ut.dwHighDateTime;
                cpu_100ns = k.QuadPart + u.QuadPart;
            }
            unsigned long long mem = 0;
            PROCESS_MEMORY_COUNTERS pmc;
            pmc.cb = sizeof(pmc);
            if (GetProcessMemoryInfo(h, &pmc, sizeof(pmc))) {
                mem = pmc.WorkingSetSize;
            }
            CloseHandle(h);

            double cpu_pct = 0.0;
            for (int i = 0; i < g_prev_n; i++) {
                if (g_prev[i].pid == pe.th32ProcessID) {
                    ULONGLONG d_cpu = cpu_100ns >= g_prev[i].cpu_100ns ? cpu_100ns - g_prev[i].cpu_100ns : 0;
                    ULONGLONG d_ms = now_ms >= g_prev[i].wall_ms ? now_ms - g_prev[i].wall_ms : 0;
                    if (d_ms > 0) {
                        double cpu_seconds = (double)d_cpu / 1e7;
                        double wall_seconds = (double)d_ms / 1000.0;
                        cpu_pct = cpu_seconds / (wall_seconds * (double)cores) * 100.0;
                        if (cpu_pct < 0.0) cpu_pct = 0.0;
                        if (cpu_pct > 100.0) cpu_pct = 100.0;
                    }
                    break;
                }
            }
            /* Carry only active PIDs into next table: exited PIDs pruned, no bulk wipe */
            if (next_n < PROC_PREV) {
                g_next[next_n].pid = pe.th32ProcessID;
                g_next[next_n].cpu_100ns = cpu_100ns;
                g_next[next_n].wall_ms = now_ms;
                next_n++;
            }

            if (n < PROC_SLOTS) {
                proc_item_t* it = &items[n++];
                WideCharToMultiByte(CP_UTF8, 0, pe.szExeFile, -1, it->name, sizeof(it->name), NULL, NULL);
                it->name[sizeof(it->name) - 1] = '\0';
                it->pid = pe.th32ProcessID;
                it->cpu = cpu_pct;
                it->mem = mem;
            }
        } while (Process32NextW(snap, &pe));
    }
    CloseHandle(snap);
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
        memcpy(o->name, items[i].name, sizeof(o->name));
        o->pid = items[i].pid;
        o->cpu_percent = items[i].cpu;
        o->mem_bytes = items[i].mem;
    }
    ReleaseSRWLockExclusive(&g_proc_lock);
    return take;
}

#else

int promenthus_host_stats(promenthus_host_stats_t* out) {
    (void)out;
    return -4;
}

int promenthus_top_processes(promenthus_process_info_t* out, int max_count, int sort_by_memory) {
    (void)out;
    (void)max_count;
    (void)sort_by_memory;
    return -4;
}

#endif
