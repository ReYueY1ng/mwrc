// MWRC client loader for Android: borrows the game's own lua_State.
//
// The game ships no lua51.dll: LuaJIT plus the whole Lua 5.1 C API are
// exported by liblibGameApp.so, and that library is mapped TWICE in the
// process (the linker's copy and a private one the engine actually executes).
// dlsym() returns the linker's copy, so patching only that address never
// fires; install_hook() therefore derives lua_pcall's file offset and patches
// every executable mapping of the same file that covers it.
//
// Nothing here creates a VM. The whole Lua 5.1 C API is exported by
// liblibGameApp.so, so dlsym(RTLD_DEFAULT, ...) finds it. The only change to
// the game is ONE 4-byte branch at the entry of lua_pcall (4-aligned store,
// atomic on aarch64), pointing at a page mmapped within +/-128 MiB. That page
// replays the instruction we displaced and jumps back to lua_pcall+4, so the
// engine sees the exact original behaviour. The handler calls the trampoline,
// and once the script globals are up it runs the payload on threadpool.work,
// then puts the original 4 bytes back.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <link.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

typedef struct lua_State lua_State;
typedef int (*lua_checkstack_t)(lua_State*, int);
typedef void (*lua_settop_t)(lua_State*, int);
typedef int (*lua_type_t)(lua_State*, int);
typedef const char* (*lua_tolstring_t)(lua_State*, int, size_t*);
typedef void (*lua_getfield_t)(lua_State*, int, const char*);
typedef void (*lua_setfield_t)(lua_State*, int, const char*);
typedef void (*lua_createtable_t)(lua_State*, int, int);
typedef void (*lua_pushlstring_t)(lua_State*, const char*, size_t);
typedef void (*lua_pushnumber_t)(lua_State*, double);
typedef void (*lua_pushnil_t)(lua_State*);
typedef void (*lua_insert_t)(lua_State*, int);
typedef void (*lua_pushcclosure_t)(lua_State*, int (*)(lua_State*), int);
typedef int (*luaL_loadbuffer_t)(lua_State*, const char*, size_t, const char*);
typedef int (*lua_pcall_t)(lua_State*, int, int, int);
typedef int (*lua_gettop_t)(lua_State*);

#define LUA_GLOBALSINDEX (-10002)
#define LUA_TSTRING 4
#define LUA_TTABLE 5
#define LUA_TFUNCTION 6
#define LUA_OK 0
#define NEAR_STEP 0x4000
#define NEAR_RANGE (1 << 27)

static lua_checkstack_t g_checkstack;
static lua_settop_t g_settop;
static lua_type_t g_type;
static lua_tolstring_t g_tolstr;
static lua_getfield_t g_getfield;
static lua_setfield_t g_setfield;
static lua_createtable_t g_createtable;
static lua_pushlstring_t g_pushlstring;
static lua_pushnumber_t g_pushnumber;
static lua_pushnil_t g_pushnil;
static lua_insert_t g_insert;
static lua_pushcclosure_t g_pushcclosure;
static luaL_loadbuffer_t g_loadbuffer;
static lua_pcall_t g_pcall;
static lua_gettop_t g_gettop;

#define MAX_SITES 8
struct site {
    unsigned char* entry;    // patched function entry
    unsigned char* page;     // near page with [entry stub][resume trampoline]
    unsigned int original;   // displaced instruction
};
static struct site g_sites[MAX_SITES];
static int g_nsites;
static volatile int g_done;          // payload handled
static volatile int g_busy;
static volatile int g_skip;
static int g_fd = -1;

#include "mwrc_payload.h"

static const char kBootChunk[] =
    "local src, report, native, cfg = ...\n"
    "local function say(t) if report then pcall(report, tostring(t)) end end\n"
    "if type(src) ~= 'string' or type(native) ~= 'function' then\n"
    "    say('payload or native loader missing') return 'load failed'\n"
    "end\n"
    "local c = cfg\n"
    "if type(c) ~= 'table' then c = { host = '127.0.0.1', port = 11455, token = '', protocol = 1 } end\n"
    "local set_ok = pcall(function() rawset(_G, 'MWRC_CONFIG', c) end)\n"
    "if not set_ok then say('MWRC_CONFIG not published; global writes are blocked') end\n"
    "say('MWRC_CONFIG host=' .. tostring(c.host) .. ' port=' .. tostring(c.port) ..\n"
    "    ' protocol=' .. tostring(c.protocol) .. ' token_len=' .. tostring(#tostring(c.token)))\n"
    "local published = pcall(function()\n"
    "    local box = rawget(_G, 'MWRC')\n"
    "    if type(box) ~= 'table' then box = {} rawset(_G, 'MWRC', box) end\n"
    "    box.loadstring = native\n"
    "end)\n"
    "if not published then say('MWRC.loadstring not published; global writes are blocked') end\n"
    "local function trace(e)\n"
    "    local tb = (debug and debug.traceback) and debug.traceback('', 2) or ''\n"
    "    return tostring(e) .. (tb ~= '' and ('\\n' .. tb) or '')\n"
    "end\n"
    "local function run()\n"
    "    local chunk, err = native(src, '@MWRCClient.lua')\n"
    "    if not chunk then say('payload error: compile: ' .. tostring(err)) return 'compile failed' end\n"
    "    local ok, res = xpcall(chunk, trace)\n"
    "    if not ok then say('payload error: ' .. tostring(res)) return 'payload raised' end\n"
    "    return 'payload ok'\n"
    "end\n"
    "if type(threadpool) == 'table' and type(threadpool.work) == 'function' then\n"
    "    local ok, started = pcall(threadpool.work, threadpool, run)\n"
    "    if ok and started then say('payload ran on a threadpool worker') return 'payload ok' end\n"
    "    say('threadpool.work refused, running inline: ' .. tostring(started))\n"
    "end\n"
    "return run()\n";

static void logf(const char* fmt, ...) {
    char line[2048];
    va_list args;
    va_start(args, fmt);
    int n = vsnprintf(line, sizeof(line), fmt, args);
    va_end(args);
    if (n > 0 && g_fd >= 0) {
        ssize_t ignored = write(g_fd, line, (size_t)n);
        (void)ignored;
    }
}

static int real_gettop(lua_State* L) {
    const char** slots = (const char**)L;
    return (int)((slots[5] - slots[4]) >> 3);
}

static const char* top_string(lua_State* L, int idx) {
    if (g_type(L, idx) != LUA_TSTRING) return "(non-string)";
    size_t len = 0;
    const char* text = g_tolstr(L, idx, &len);
    return text ? text : "";
}

static void set_field(lua_State* L, int idx, const char* key) { g_setfield(L, idx, key); }
static void get_field(lua_State* L, int idx, const char* key) { g_getfield(L, idx, key); }

static int c_report(lua_State* L) {
    logf("[payload] %s\n", top_string(L, 1));
    return 0;
}

static int c_loadstring(lua_State* L) {
    if (g_type(L, 1) != LUA_TSTRING) {
        g_pushnil(L);
        g_pushlstring(L, "MWRC.loadstring expects a string", 32);
        return 2;
    }
    size_t len = 0;
    const char* code = g_tolstr(L, 1, &len);
    const char* name = "=MWRC.loadstring";
    if (g_type(L, 2) == LUA_TSTRING) {
        const char* given = g_tolstr(L, 2, 0);
        if (given) name = given;
    }
    if (g_loadbuffer(L, code, len, name) == LUA_OK) return 1;
    g_pushnil(L);
    g_insert(L, -2);
    return 2;
}

static void push_config(lua_State* L) {
    g_createtable(L, 0, 4);
    g_pushlstring(L, MWRC_HOST, sizeof(MWRC_HOST) - 1);
    set_field(L, -2, "host");
    g_pushnumber(L, (double)MWRC_PORT);
    set_field(L, -2, "port");
    g_pushlstring(L, MWRC_TOKEN, sizeof(MWRC_TOKEN) - 1);
    set_field(L, -2, "token");
    g_pushnumber(L, 1);
    set_field(L, -2, "protocol");
}

static int field_is(lua_State* L, const char* table, const char* field, int want) {
    int top = real_gettop(L);
    get_field(L, LUA_GLOBALSINDEX, table);
    int ok = g_type(L, -1) == LUA_TTABLE;
    if (ok) {
        get_field(L, -1, field);
        ok = g_type(L, -1) == want;
    }
    g_settop(L, top);
    return ok;
}

static int env_ready(lua_State* L) {
    return field_is(L, "threadpool", "work", LUA_TFUNCTION) &&
           field_is(L, "LuaWebSocketMgr", "openLuaWebSocket", LUA_TFUNCTION) &&
           field_is(L, "AccountManager", "getUin", LUA_TFUNCTION);
}

static void restore_entries(void) {
    long page = sysconf(_SC_PAGESIZE);
    for (int i = 0; i < g_nsites; ++i) {
        unsigned char* site = g_sites[i].entry;
        if (!site) continue;
        uintptr_t start = (uintptr_t)site & ~(uintptr_t)(page - 1);
        size_t len = (size_t)((site - (unsigned char*)start) + 4);
        if (mprotect((void*)start, len, PROT_READ | PROT_WRITE | PROT_EXEC) == 0) {
            memcpy(site, &g_sites[i].original, 4);
            __builtin___clear_cache((char*)site, (char*)site + 4);
            mprotect((void*)start, len, PROT_READ | PROT_EXEC);
        }
        g_sites[i].entry = 0;
    }
    logf("[mwrc] all lua_pcall entries restored\n");
}

__attribute__((used, noinline)) static void run_payload(lua_State* L) {
    int top = real_gettop(L);
    if (g_checkstack && !g_checkstack(L, 16)) {
        logf("[mwrc] lua_checkstack refused\n");
        return;
    }
    if (g_loadbuffer(L, kBootChunk, sizeof(kBootChunk) - 1, "@mwrc_boot.lua") != LUA_OK) {
        logf("[mwrc] boot compile failed: %s\n", top_string(L, -1));
        g_settop(L, top);
        return;
    }
    g_pushlstring(L, (const char*)MWRC_PAYLOAD, MWRC_PAYLOAD_LEN);
    g_pushcclosure(L, c_report, 0);
    g_pushcclosure(L, c_loadstring, 0);
    push_config(L);
    int status = g_pcall(L, 4, 1, 0);
    logf("[mwrc] boot %s: %s\n", status == LUA_OK ? "ok" : "raised", top_string(L, -1));
    g_settop(L, top);
}

typedef int (*pcall_fn)(lua_State*, int, int, int);

// Every patched copy hands us its index in x4 (see stub_entry). The resume
// trampoline for that copy replays the displaced instruction and rejoins the
// real function at entry+4, so callers see untouched semantics.
__attribute__((used, noinline)) static int handler_c(lua_State* L, int nargs, int nresults, int errfunc, long which) {
    if (which < 0 || which >= g_nsites) return 0;
    struct site* s = &g_sites[which];
    unsigned char* resume = s->page + 0x20;
    int rc = ((pcall_fn)(void*)resume)(L, nargs, nresults, errfunc);
    if (__atomic_load_n(&g_done, __ATOMIC_ACQUIRE) == 0 &&
        (__atomic_add_fetch(&g_skip, 1, __ATOMIC_RELAXED) & 7) == 0) {
        int expected = 0;
        if (__atomic_compare_exchange_n(&g_busy, &expected, 1, 0, __ATOMIC_ACQ_REL,
                                        __ATOMIC_RELAXED)) {
            if (env_ready(L)) {
                logf("[mwrc] script env ready (copy %ld), running payload\n", which);
                run_payload(L);
                __atomic_store_n(&g_done, 1, __ATOMIC_RELEASE);
                restore_entries();
            }
            __atomic_store_n(&g_busy, 0, __ATOMIC_RELEASE);
        }
    }
    return rc;
}

__attribute__((used, naked)) static void stub_entry(void) {
    __asm__ volatile(
        "mov x4, x17\n"
        "b handler_c\n");
}

struct find_ctx { void* base; };

static int find_cb(struct dl_phdr_info* info, size_t size, void* data) {
    (void)size;
    struct find_ctx* ctx = (struct find_ctx*)data;
    if (info->dlpi_name && strstr(info->dlpi_name, "liblibGameApp.so")) {
        ctx->base = (void*)(uintptr_t)info->dlpi_addr;
        return 1;
    }
    return 0;
}

static void* find_module_base(void) {
    struct find_ctx ctx = {0};
    dl_iterate_phdr(find_cb, &ctx);
    return ctx.base;
}

static unsigned char* alloc_near(unsigned char* site) {
    long page = sysconf(_SC_PAGESIZE);
    uintptr_t base = (uintptr_t)site & ~(uintptr_t)(NEAR_STEP - 1);
    for (int step = 1; step <= NEAR_RANGE / NEAR_STEP; ++step) {
        for (int dir = -1; dir <= 1; dir += 2) {
            intptr_t delta = (intptr_t)dir * (intptr_t)step * NEAR_STEP;
            if ((intptr_t)base + delta < (intptr_t)page) continue;
            void* p = mmap((void*)((intptr_t)base + delta), (size_t)NEAR_STEP,
                            PROT_READ | PROT_WRITE | PROT_EXEC,
                            MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
            if (p != MAP_FAILED) return (unsigned char*)p;
        }
    }
    return 0;
}

static int install_hook(void) {
    unsigned char* sym = (unsigned char*)g_pcall;
    if (!sym) {
        logf("[mwrc] lua_pcall not found\n");
        return 0;
    }

    // Which file offset is lua_pcall? Use the mapping that contains it.
    char want_path[512] = {0};
    uint64_t sym_off = 0;
    {
        FILE* fp = fopen("/proc/self/maps", "r");
        if (!fp) return 0;
        char line[1024];
        while (fgets(line, sizeof(line), fp)) {
            unsigned long s, e;
            unsigned long long off;
            char perms[8], rest[800] = {0};
            if (sscanf(line, "%lx-%lx %7s %llx %*s %*s %799[^\n]", &s, &e, perms, &off, rest) < 5)
                continue;
            if ((uintptr_t)sym < s || (uintptr_t)sym >= e) continue;
            char* p = rest;
            while (*p == ' ') ++p;
            strncpy(want_path, p, sizeof(want_path) - 1);
            sym_off = off + ((uint64_t)(uintptr_t)sym - s);
            break;
        }
        fclose(fp);
    }
    if (!want_path[0]) {
        logf("[mwrc] cannot map lua_pcall to a file offset\n");
        return 0;
    }

    // Patch the entry in every executable mapping of that file which covers it.
    uint64_t ldr = 0x58000050, br = 0xd61f0200;
    uintptr_t stub = (uintptr_t)&stub_entry;
    static void* const keep[] __attribute__((used)) = { (void*)&handler_c, (void*)&run_payload };
    FILE* fp = fopen("/proc/self/maps", "r");
    if (!fp) return 0;
    char line[1024];
    while (fgets(line, sizeof(line), fp) && g_nsites < MAX_SITES) {
        unsigned long s, e;
        unsigned long long off;
        char perms[8], rest[800] = {0};
        if (sscanf(line, "%lx-%lx %7s %llx %*s %*s %799[^\n]", &s, &e, perms, &off, rest) < 5)
            continue;
        if (perms[2] != 'x') continue;
        char* p = rest;
        while (*p == ' ') ++p;
        if (strcmp(p, want_path) != 0) continue;
        uint64_t len = (uint64_t)e - s;
        if (sym_off < off || sym_off >= off + len) continue;

        unsigned char* site = (unsigned char*)(s + (sym_off - off));
        unsigned char* page = alloc_near(site);
        if (!page) {
            logf("[mwrc] no near page for site %p\n", (void*)site);
            continue;
        }
        struct site* rec = &g_sites[g_nsites];
        rec->entry = site;
        rec->page = page;
        memcpy(&rec->original, site, 4);

        // entry trampoline at page+0: movz x17,#idx ; ldr x16,#8 ; br x16 ; .quad stub
        uint32_t movz = 0xD2800011u | ((uint32_t)g_nsites << 5);
        memcpy(page + 0, &movz, 4);
        memcpy(page + 4, &ldr, 4);
        memcpy(page + 8, &br, 4);
        memcpy(page + 12, &stub, 8);

        // resume trampoline at page+0x20: original ; ldr ; br ; .quad site+4
        uintptr_t resume = (uintptr_t)site + 4;
        memcpy(page + 0x20, &rec->original, 4);
        memcpy(page + 0x24, &ldr, 4);
        memcpy(page + 0x28, &br, 4);
        memcpy(page + 0x2c, &resume, 8);
        __builtin___clear_cache((char*)page, (char*)page + 0x40);

        intptr_t delta = (intptr_t)page - (intptr_t)site;
        if (delta < -NEAR_RANGE || delta >= NEAR_RANGE || (delta & 3) != 0) {
            logf("[mwrc] delta invalid for %p: %lld\n", (void*)site, (long long)delta);
            continue;
        }
        uint32_t branch = 0x14000000u | (uint32_t)((delta >> 2) & 0x03FFFFFF);

        long pg = sysconf(_SC_PAGESIZE);
        uintptr_t ps = (uintptr_t)site & ~(uintptr_t)(pg - 1);
        size_t plen = (size_t)((site - (unsigned char*)ps) + 4);
        if (mprotect((void*)ps, plen, PROT_READ | PROT_WRITE | PROT_EXEC) != 0) {
            logf("[mwrc] mprotect failed for %p errno=%d\n", (void*)site, errno);
            continue;
        }
        memcpy(site, &branch, 4);
        __builtin___clear_cache((char*)site, (char*)site + 4);
        mprotect((void*)ps, plen, PROT_READ | PROT_EXEC);
        logf("[mwrc] patched copy %d site=%p page=%p delta=%lld\n", g_nsites, (void*)site,
             (void*)page, (long long)delta);
        g_nsites++;
    }
    fclose(fp);
    logf("[mwrc] %d lua_pcall copies patched\n", g_nsites);
    return g_nsites > 0;
}

static void* resolve_symbol(const char* name) {
    void* p = dlsym(RTLD_DEFAULT, name);
    if (p) return p;
    void* h = dlopen("liblibGameApp.so", RTLD_NOLOAD | RTLD_LAZY);
    if (!h) h = dlopen("liblibGameApp.so", RTLD_LAZY);
    if (h) p = dlsym(h, name);
    return p;
}

static int resolve(void) {
    g_checkstack = (lua_checkstack_t)resolve_symbol("lua_checkstack");
    g_settop = (lua_settop_t)resolve_symbol("lua_settop");
    g_type = (lua_type_t)resolve_symbol("lua_type");
    g_tolstr = (lua_tolstring_t)resolve_symbol("lua_tolstring");
    g_getfield = (lua_getfield_t)resolve_symbol("lua_getfield");
    g_setfield = (lua_setfield_t)resolve_symbol("lua_setfield");
    g_createtable = (lua_createtable_t)resolve_symbol("lua_createtable");
    g_pushlstring = (lua_pushlstring_t)resolve_symbol("lua_pushlstring");
    g_pushnumber = (lua_pushnumber_t)resolve_symbol("lua_pushnumber");
    g_pushnil = (lua_pushnil_t)resolve_symbol("lua_pushnil");
    g_insert = (lua_insert_t)resolve_symbol("lua_insert");
    g_pushcclosure = (lua_pushcclosure_t)resolve_symbol("lua_pushcclosure");
    g_loadbuffer = (luaL_loadbuffer_t)resolve_symbol("luaL_loadbuffer");
    g_pcall = (lua_pcall_t)resolve_symbol("lua_pcall");
    g_gettop = (lua_gettop_t)resolve_symbol("lua_gettop");
    int ok = g_checkstack && g_settop && g_type && g_tolstr && g_getfield && g_setfield &&
             g_createtable && g_pushlstring && g_pushnumber && g_pushnil && g_insert &&
             g_pushcclosure && g_loadbuffer && g_pcall;
    if (!ok) logf("[mwrc] lua C API incomplete\n");
    return ok;
}

// MWRC_ANDROID_LOG wins; otherwise log next to the app's own data, which is
// the only place an app process may write (and the only place this library may
// be dlopen()ed from, see README).
static void log_path(char* out, size_t cap) {
    const char* env = getenv("MWRC_ANDROID_LOG");
    if (env && *env) {
        snprintf(out, cap, "%s", env);
        return;
    }
    char cmd[256] = {0};
    int fd = open("/proc/self/cmdline", O_RDONLY);
    if (fd >= 0) {
        ssize_t n = read(fd, cmd, sizeof(cmd) - 1);
        close(fd);
        if (n > 0) cmd[n] = 0;
    }
    if (cmd[0]) {
        snprintf(out, cap, "/data/data/%s/files/mwrc_android.log", cmd);
        return;
    }
    snprintf(out, cap, "/data/local/tmp/mwrc_android.log");
}

__attribute__((constructor)) static void mwrc_main(void) {
    char path[512];
    log_path(path, sizeof(path));
    g_fd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0666);
    if (g_fd < 0) g_fd = open("/data/local/tmp/mwrc_android.log", O_WRONLY | O_CREAT | O_APPEND, 0666);
    logf("[mwrc] constructor pid=%d base=%p\n", (int)getpid(), find_module_base());
    if (!resolve()) return;
    logf("[mwrc] lua_pcall=%p lua_gettop=%p\n", (void*)g_pcall, (void*)g_gettop);
    install_hook();
}
