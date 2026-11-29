#include <windows.h>
#include <psapi.h>

#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#include "lua51_api.h"

// The game's script API only exists in the game's own lua_State, so this loader
// arms a lua_pcall hook and runs the payload on that same state instead of
// creating a second VM, which is what crashed the game before.

namespace {

constexpr int kMaxSlots = 64;
constexpr DWORD kDefaultWaitMs = 120000;
constexpr size_t kMaxPayload = 64u << 20;
constexpr size_t kMaxConfig = 64u << 10;

// The connection values the payload republishes as _G.MWRC_CONFIG. They travel
// as a Lua table pushed by the C side, never spliced into the payload text, so a
// token or host can never turn into Lua source.
struct ConnectConfig {
    std::string host = "127.0.0.1";
    unsigned int port = 11455;
    std::string token;
    unsigned int protocol = 1;
    std::string script;
};

struct Slot {
    void** address;
    void* original;
};

int HookPcall(lua_State* L, int nargs, int nresults, int errfunc);

LuaApi g_api;
lua_pcall_t g_real_pcall = nullptr;
std::string g_payload;
ConnectConfig g_config;
std::wstring g_script_path;
std::wstring g_config_path;
std::wstring g_log_path;
HMODULE g_self = nullptr;
Slot g_slots[kMaxSlots];
int g_slot_count = 0;
volatile LONG g_phase = 0;
volatile LONG g_probe_lock = 0;
volatile LONG g_probe_skip = 0;
ULONGLONG g_armed_at = 0;
CRITICAL_SECTION g_log_lock;
bool g_log_ready = false;

// Compiles the payload with the native loader and runs it exactly once.
// threadpool.tick must not be used here: it only appends to env.frame_callback
// and threadpool:update replays that whole list every frame until kick(seq), so
// a tick-scheduled payload re-runs on every frame and keeps MWRCClient
// reloading. threadpool.work runs the function on a worker coroutine once.
const char kBootChunk[] =
    "local src, report, native, cfg = ...\n"
    "local function say(t) if report then pcall(report, tostring(t)) end end\n"
    "if type(src) ~= 'string' or type(native) ~= 'function' then\n"
    "    say('payload or native loader missing')\n"
    "    return 'load failed'\n"
    "end\n"
    "local cfg_decoded = cfg\n"
    "if type(cfg_decoded) ~= 'table' then\n"
    "    cfg_decoded = { host = '127.0.0.1', port = 11455, token = '', protocol = 1 }\n"
    "end\n"
    "local configured = pcall(function() rawset(_G, 'MWRC_CONFIG', cfg_decoded) end)\n"
    "if not configured then say('MWRC_CONFIG not published; global writes are blocked') end\n"
    "say('MWRC_CONFIG host=' .. tostring(cfg_decoded.host) .. ' port=' .. tostring(cfg_decoded.port) ..\n"
    "    ' protocol=' .. tostring(cfg_decoded.protocol) .. ' token_len=' .. tostring(#tostring(cfg_decoded.token)))\n"
    "local ok, mwrc = pcall(function() return _G end)\n"
    "if not ok or type(mwrc) ~= 'table' then\n"
    "    say('no global table; MWRC.loadstring not published')\n"
    "else\n"
    "    local published = pcall(function()\n"
    "        local box = rawget(mwrc, 'MWRC')\n"
    "        if type(box) ~= 'table' then box = {} rawset(mwrc, 'MWRC', box) end\n"
    "        box.loadstring = native\n"
    "    end)\n"
    "    if not published then say('MWRC.loadstring not published; global writes are blocked') end\n"
    "end\n"
    "local function trace(e)\n"
    "    local tb = (debug and debug.traceback) and debug.traceback('', 2) or ''\n"
    "    return tostring(e) .. (tb ~= '' and ('\\n' .. tb) or '')\n"
    "end\n"
    "local function run()\n"
    "    local chunk, err = native(src, '@inject.lua')\n"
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

void Log(const char* format, ...) {
    char line[4096];
    va_list args;
    va_start(args, format);
    vsnprintf(line, sizeof(line), format, args);
    va_end(args);
    if (g_log_ready) EnterCriticalSection(&g_log_lock);
    FILE* file = _wfopen(g_log_path.c_str(), L"ab");
    if (file) {
        fputs(line, file);
        fflush(file);
        fclose(file);
    }
    if (g_log_ready) LeaveCriticalSection(&g_log_lock);
}

std::wstring ModuleDirectory(HMODULE module) {
    wchar_t path[MAX_PATH];
    DWORD len = GetModuleFileNameW(module, path, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) return std::wstring();
    std::wstring full(path, len);
    size_t slash = full.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring() : full.substr(0, slash + 1);
}

bool ReadWholeFile(const std::wstring& path, size_t max_size, std::string* out) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size{};
    bool ok = GetFileSizeEx(file, &size) && size.QuadPart > 0 && (size_t)size.QuadPart <= max_size;
    if (ok) {
        out->resize((size_t)size.QuadPart);
        DWORD read = 0;
        ok = ReadFile(file, &(*out)[0], (DWORD)out->size(), &read, nullptr) && read == out->size();
    }
    CloseHandle(file);
    return ok;
}

std::wstring Utf8ToWide(const std::string& text) {
    if (text.empty()) return std::wstring();
    int size = MultiByteToWideChar(CP_UTF8, 0, text.data(), (int)text.size(), nullptr, 0);
    if (size <= 0) return std::wstring();
    std::wstring out((size_t)size, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text.data(), (int)text.size(), &out[0], size);
    return out;
}

std::wstring EnvPath(const wchar_t* name, const std::wstring& fallback) {
    wchar_t value[MAX_PATH];
    if (GetEnvironmentVariableW(name, value, MAX_PATH) > 0) return std::wstring(value);
    return fallback;
}

// Minimal reader for the flat JSON object Injector.exe writes. Unknown keys are
// skipped and a malformed file is rejected as a whole, so the caller keeps its
// defaults instead of injecting half a configuration.
struct JsonCursor {
    const char* p;
    const char* end;
};

void SkipSpace(JsonCursor& c) {
    while (c.p < c.end && (*c.p == ' ' || *c.p == '\t' || *c.p == '\r' || *c.p == '\n')) ++c.p;
}

bool ParseJsonString(JsonCursor& c, std::string* out) {
    if (c.p >= c.end || *c.p != '"') return false;
    ++c.p;
    out->clear();
    while (c.p < c.end) {
        char ch = *c.p++;
        if (ch == '"') return true;
        if (ch != '\\') {
            out->push_back(ch);
            continue;
        }
        if (c.p >= c.end) return false;
        char esc = *c.p++;
        if (esc == '"' || esc == '\\' || esc == '/') {
            out->push_back(esc);
        } else if (esc == 'n') {
            out->push_back('\n');
        } else if (esc == 'r') {
            out->push_back('\r');
        } else if (esc == 't') {
            out->push_back('\t');
        } else if (esc == 'u') {
            if (c.end - c.p < 4) return false;
            unsigned code = (unsigned)std::strtoul(std::string(c.p, 4).c_str(), nullptr, 16);
            c.p += 4;
            if (code < 0x80) {
                out->push_back((char)code);
            } else if (code < 0x800) {
                out->push_back((char)(0xC0 | (code >> 6)));
                out->push_back((char)(0x80 | (code & 0x3F)));
            } else {
                out->push_back((char)(0xE0 | (code >> 12)));
                out->push_back((char)(0x80 | ((code >> 6) & 0x3F)));
                out->push_back((char)(0x80 | (code & 0x3F)));
            }
        } else {
            return false;
        }
    }
    return false;
}

bool ParseJsonNumber(JsonCursor& c, double* out) {
    char* stop = nullptr;
    *out = std::strtod(c.p, &stop);
    if (stop == c.p) return false;
    c.p = stop;
    return true;
}

bool SkipJsonValue(JsonCursor& c) {
    SkipSpace(c);
    std::string ignored;
    double number = 0;
    if (c.p < c.end && *c.p == '"') return ParseJsonString(c, &ignored);
    if (ParseJsonNumber(c, &number)) return true;
    while (c.p < c.end && *c.p != ',' && *c.p != '}') ++c.p;
    return true;
}

bool ApplyConfigNumber(double value, unsigned int max, unsigned int* out) {
    if (value < 1 || value > (double)max) return false;
    *out = (unsigned int)value;
    return true;
}

bool LoadConnectConfig(const std::wstring& path, ConnectConfig* config) {
    std::string text;
    if (!ReadWholeFile(path, kMaxConfig, &text)) return false;
    JsonCursor c{text.data(), text.data() + text.size()};
    SkipSpace(c);
    if (c.p >= c.end || *c.p != '{') return false;
    ++c.p;
    while (true) {
        SkipSpace(c);
        if (c.p >= c.end) return false;
        if (*c.p == '}') return true;
        std::string key;
        if (!ParseJsonString(c, &key)) return false;
        SkipSpace(c);
        if (c.p >= c.end || *c.p != ':') return false;
        ++c.p;
        SkipSpace(c);
        if (key == "host") {
            if (!ParseJsonString(c, &config->host)) return false;
        } else if (key == "token") {
            if (!ParseJsonString(c, &config->token)) return false;
        } else if (key == "script") {
            if (!ParseJsonString(c, &config->script)) return false;
        } else if (key == "port") {
            double value = 0;
            if (!ParseJsonNumber(c, &value)) return false;
            if (!ApplyConfigNumber(value, 65535, &config->port)) {
                Log("[loader] config: port out of range, keeping %u\n", config->port);
            }
        } else if (key == "protocol") {
            double value = 0;
            if (!ParseJsonNumber(c, &value)) return false;
            if (!ApplyConfigNumber(value, 1000, &config->protocol)) {
                Log("[loader] config: protocol out of range, keeping %u\n", config->protocol);
            }
        } else {
            if (!SkipJsonValue(c)) return false;
        }
        SkipSpace(c);
        if (c.p < c.end && *c.p == ',') {
            ++c.p;
            continue;
        }
        if (c.p < c.end && *c.p == '}') return true;
        return false;
    }
}

std::string RedactedToken(const std::string& token) {
    if (token.empty()) return "(empty)";
    return token.substr(0, 4) + "\xe2\x80\xa6";
}

bool ResolveLuaApi(HMODULE lua) {
    auto sym = [lua](const char* name) { return reinterpret_cast<void*>(GetProcAddress(lua, name)); };
    g_api.loadbuffer = reinterpret_cast<luaL_loadbuffer_t>(sym("luaL_loadbuffer"));
    g_api.pcall = reinterpret_cast<lua_pcall_t>(sym("lua_pcall"));
    g_api.gettop = reinterpret_cast<lua_gettop_t>(sym("lua_gettop"));
    g_api.settop = reinterpret_cast<lua_settop_t>(sym("lua_settop"));
    g_api.checkstack = reinterpret_cast<lua_checkstack_t>(sym("lua_checkstack"));
    g_api.tolstring = reinterpret_cast<lua_tolstring_t>(sym("lua_tolstring"));
    g_api.pushlstring = reinterpret_cast<lua_pushlstring_t>(sym("lua_pushlstring"));
    g_api.pushnumber = reinterpret_cast<lua_pushnumber_t>(sym("lua_pushnumber"));
    g_api.createtable = reinterpret_cast<lua_createtable_t>(sym("lua_createtable"));
    g_api.setfield = reinterpret_cast<lua_setfield_t>(sym("lua_setfield"));
    g_api.type = reinterpret_cast<lua_type_t>(sym("lua_type"));
    g_api.getfield = reinterpret_cast<lua_getfield_t>(sym("lua_getfield"));
    g_api.pushnil = reinterpret_cast<lua_pushnil_t>(sym("lua_pushnil"));
    g_api.insert = reinterpret_cast<lua_insert_t>(sym("lua_insert"));
    g_api.pushcclosure = reinterpret_cast<lua_pushcclosure_t>(sym("lua_pushcclosure"));
    g_real_pcall = g_api.pcall;
    return g_api.loadbuffer && g_api.pcall && g_api.gettop && g_api.settop && g_api.checkstack &&
           g_api.tolstring && g_api.pushlstring && g_api.pushnumber && g_api.createtable &&
           g_api.setfield && g_api.pushcclosure && g_api.type && g_api.getfield && g_api.pushnil &&
           g_api.insert;
}

bool IsLua51Dll(const char* name) {
    const char* base = name;
    for (const char* p = name; *p; ++p) {
        if (*p == '\\' || *p == '/') base = p + 1;
    }
    return _stricmp(base, "lua51.dll") == 0;
}

bool PatchModuleImports(HMODULE module) {
    BYTE* base = (BYTE*)module;
    IMAGE_DOS_HEADER* dos = (IMAGE_DOS_HEADER*)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
    IMAGE_NT_HEADERS* nt = (IMAGE_NT_HEADERS*)(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return false;
    IMAGE_DATA_DIRECTORY& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return false;

    bool patched = false;
    IMAGE_IMPORT_DESCRIPTOR* desc = (IMAGE_IMPORT_DESCRIPTOR*)(base + dir.VirtualAddress);
    for (; desc->Name; ++desc) {
        if (!IsLua51Dll((const char*)(base + desc->Name))) continue;
        IMAGE_THUNK_DATA* lookup = desc->OriginalFirstThunk
                                       ? (IMAGE_THUNK_DATA*)(base + desc->OriginalFirstThunk)
                                       : (IMAGE_THUNK_DATA*)(base + desc->FirstThunk);
        IMAGE_THUNK_DATA* address = (IMAGE_THUNK_DATA*)(base + desc->FirstThunk);
        for (; lookup->u1.AddressOfData; ++lookup, ++address) {
            if (lookup->u1.Ordinal & IMAGE_ORDINAL_FLAG) continue;
            IMAGE_IMPORT_BY_NAME* hint = (IMAGE_IMPORT_BY_NAME*)(base + lookup->u1.AddressOfData);
            if (std::strcmp((const char*)hint->Name, "lua_pcall") != 0) continue;
            if (g_slot_count >= kMaxSlots) return patched;
            void** slot = (void**)&address->u1.Function;
            DWORD previous = 0;
            if (!VirtualProtect(slot, sizeof(void*), PAGE_READWRITE, &previous)) continue;
            g_slots[g_slot_count].address = slot;
            g_slots[g_slot_count].original = *slot;
            ++g_slot_count;
            *slot = (void*)&HookPcall;
            VirtualProtect(slot, sizeof(void*), previous, &previous);
            patched = true;
        }
    }
    return patched;
}

void RestoreImports() {
    for (int i = 0; i < g_slot_count; ++i) {
        DWORD previous = 0;
        if (!VirtualProtect(g_slots[i].address, sizeof(void*), PAGE_READWRITE, &previous)) continue;
        *g_slots[i].address = g_slots[i].original;
        VirtualProtect(g_slots[i].address, sizeof(void*), previous, &previous);
    }
    g_slot_count = 0;
}

bool PatchAllModules() {
    HMODULE modules[1024];
    DWORD needed = 0;
    if (!EnumProcessModules(GetCurrentProcess(), modules, sizeof(modules), &needed)) return false;
    DWORD count = needed / sizeof(HMODULE);
    if (count > 1024) count = 1024;
    bool patched = false;
    for (DWORD i = 0; i < count; ++i) {
        if (PatchModuleImports(modules[i])) patched = true;
    }
    return patched;
}

bool GlobalIsTable(lua_State* L, const char* name) {
    int top = g_api.gettop(L);
    g_api.getfield(L, LUA_GLOBALSINDEX, name);
    bool ok = g_api.type(L, -1) == LUA_TTABLE;
    g_api.settop(L, top);
    return ok;
}

bool GlobalFieldIsFunction(lua_State* L, const char* table, const char* field) {
    int top = g_api.gettop(L);
    g_api.getfield(L, LUA_GLOBALSINDEX, table);
    bool ok = g_api.type(L, -1) == LUA_TTABLE;
    if (ok) {
        g_api.getfield(L, -1, field);
        ok = g_api.type(L, -1) == LUA_TFUNCTION;
    }
    g_api.settop(L, top);
    return ok;
}

bool GlobalFieldIsTable(lua_State* L, const char* table, const char* field) {
    int top = g_api.gettop(L);
    g_api.getfield(L, LUA_GLOBALSINDEX, table);
    bool ok = g_api.type(L, -1) == LUA_TTABLE;
    if (ok) {
        g_api.getfield(L, -1, field);
        ok = g_api.type(L, -1) == LUA_TTABLE;
    }
    g_api.settop(L, top);
    return ok;
}

bool GameEnvReady(lua_State* L) {
    return GlobalFieldIsFunction(L, "threadpool", "tick") && GlobalFieldIsTable(L, "threadpool", "env") &&
           GlobalIsTable(L, "LuaWebSocketMgr") && GlobalIsTable(L, "AccountManager");
}

bool TryProbeEnv(lua_State* L, bool* ready) {
    if (InterlockedCompareExchange(&g_probe_lock, 1, 0) != 0) return false;
    if (g_api.checkstack(L, 4)) {
        *ready = GameEnvReady(L);
    }
    InterlockedExchange(&g_probe_lock, 0);
    return true;
}

void LogTopString(lua_State* L) {
    if (g_api.type(L, -1) == LUA_TSTRING) {
        const char* text = g_api.tolstring(L, -1, nullptr);
        Log("[payload] %s\n", text ? text : "");
    } else {
        Log("[payload] (no detail)\n");
    }
}

int ReportToLog(lua_State* L) {
    const char* text = g_api.type(L, 1) == LUA_TSTRING ? g_api.tolstring(L, 1, nullptr) : "(non-string report)";
    Log("[payload] %s\n", text ? text : "");
    return 0;
}

// Exposed to the payload as MWRC.loadstring. It calls the native loader
// directly, so it keeps working after 1.61 replaced _G.loadstring with the
// security policy layer (which refuses anything that is not a literal).
int NativeLoadString(lua_State* L) {
    size_t length = 0;
    if (g_api.type(L, 1) != LUA_TSTRING) {
        g_api.pushnil(L);
        const char kBadArg[] = "MWRC.loadstring expects a string";
        g_api.pushlstring(L, kBadArg, sizeof(kBadArg) - 1);
        return 2;
    }
    const char* code = g_api.tolstring(L, 1, &length);
    const char* name = "=MWRC.loadstring";
    if (g_api.type(L, 2) == LUA_TSTRING) {
        const char* given = g_api.tolstring(L, 2, nullptr);
        if (given) name = given;
    }
    if (!g_api.checkstack(L, 3)) {
        g_api.pushnil(L);
        const char kNoStack[] = "not enough stack for MWRC.loadstring";
        g_api.pushlstring(L, kNoStack, sizeof(kNoStack) - 1);
        return 2;
    }
    if (g_api.loadbuffer(L, code, length, name) == LUA_OK) return 1;
    g_api.pushnil(L);
    g_api.insert(L, -2);
    return 2;
}

// Pushes the connection table that becomes _G.MWRC_CONFIG inside the payload.
void PushConnectConfig(lua_State* L) {
    g_api.createtable(L, 0, 4);
    g_api.pushlstring(L, g_config.host.data(), g_config.host.size());
    g_api.setfield(L, -2, "host");
    g_api.pushnumber(L, (double)g_config.port);
    g_api.setfield(L, -2, "port");
    g_api.pushlstring(L, g_config.token.data(), g_config.token.size());
    g_api.setfield(L, -2, "token");
    g_api.pushnumber(L, (double)g_config.protocol);
    g_api.setfield(L, -2, "protocol");
}

void RunPayload(lua_State* L) {
    int top = g_api.gettop(L);
    if (!g_api.checkstack(L, 12)) {
        Log("[loader] error: lua_checkstack refused the boot chunk\n");
        return;
    }
    if (g_api.loadbuffer(L, kBootChunk, sizeof(kBootChunk) - 1, "@mwrc_boot.lua") != LUA_OK) {
        LogTopString(L);
        g_api.settop(L, top);
        return;
    }
    g_api.pushlstring(L, g_payload.data(), g_payload.size());
    g_api.pushcclosure(L, ReportToLog, 0);
    g_api.pushcclosure(L, NativeLoadString, 0);
    PushConnectConfig(L);
    int status = g_api.pcall(L, 4, 1, 0);
    if (status != LUA_OK) {
        LogTopString(L);
    } else {
        LogTopString(L);
    }
    g_api.settop(L, top);
}

int HookPcall(lua_State* L, int nargs, int nresults, int errfunc) {
    if (g_phase != 0) return g_real_pcall(L, nargs, nresults, errfunc);
    if (InterlockedIncrement(&g_probe_skip) % 16 != 0) return g_real_pcall(L, nargs, nresults, errfunc);
    if (GetTickCount64() - g_armed_at > 300000) {
        if (InterlockedCompareExchange(&g_phase, 3, 0) == 0) {
            Log("[loader] error: gave up after 5 minutes without a script environment\n");
            RestoreImports();
        }
        return g_real_pcall(L, nargs, nresults, errfunc);
    }
    bool ready = false;
    if (!TryProbeEnv(L, &ready) || !ready) return g_real_pcall(L, nargs, nresults, errfunc);
    if (InterlockedCompareExchange(&g_phase, 1, 0) != 0) return g_real_pcall(L, nargs, nresults, errfunc);

    int result = g_real_pcall(L, nargs, nresults, errfunc);
    if (InterlockedCompareExchange(&g_probe_lock, 1, 0) == 0) {
        RunPayload(L);
        InterlockedExchange(&g_probe_lock, 0);
    }
    RestoreImports();
    InterlockedExchange(&g_phase, 2);
    return result;
}

DWORD ReadWaitBudgetMs() {
    wchar_t value[32];
    if (GetEnvironmentVariableW(L"MWRC_LOADER_WAIT_MS", value, 32) > 0) {
        long parsed = wcstol(value, nullptr, 10);
        if (parsed > 0 && parsed <= 1800000) return (DWORD)parsed;
    }
    return kDefaultWaitMs;
}

DWORD WINAPI ArmThread(LPVOID) {
    InitializeCriticalSection(&g_log_lock);
    g_log_ready = true;
    std::wstring dir = ModuleDirectory(g_self);
    g_log_path = EnvPath(L"MWRC_LOADER_LOG", dir + L"mwrc_loader.log");
    g_config_path = EnvPath(L"MWRC_CONNECT_CONFIG", dir + L"mwrc_connect.json");
    Log("[loader] attached to pid %lu\n", (unsigned long)GetCurrentProcessId());

    if (LoadConnectConfig(g_config_path, &g_config)) {
        Log("[loader] config %ls (host=%s port=%u token=%s protocol=%u)\n", g_config_path.c_str(),
            g_config.host.c_str(), g_config.port, RedactedToken(g_config.token).c_str(), g_config.protocol);
    } else {
        Log("[loader] config %ls unreadable; using defaults (host=127.0.0.1 port=11455)\n",
            g_config_path.c_str());
    }

    std::wstring script_fallback = dir + L"inject.lua";
    if (!g_config.script.empty()) {
        std::wstring from_config = Utf8ToWide(g_config.script);
        if (!from_config.empty()) script_fallback = from_config;
    }
    g_script_path = EnvPath(L"MWRC_INJECT_SCRIPT", script_fallback);

    if (ReadWholeFile(g_script_path, kMaxPayload, &g_payload)) {
        Log("[loader] payload %ls (%zu bytes)\n", g_script_path.c_str(), g_payload.size());
    } else {
        Log("[loader] error: cannot read payload %ls (win32 %lu)\n", g_script_path.c_str(),
            (unsigned long)GetLastError());
        return 0;
    }

    DWORD budget = ReadWaitBudgetMs();
    HMODULE lua = nullptr;
    for (DWORD waited = 0; waited < budget; waited += 250) {
        lua = GetModuleHandleW(L"lua51.dll");
        if (lua) break;
        Sleep(250);
    }
    if (!lua) {
        Log("[loader] error: lua51.dll is not loaded yet; start the game world first, then re-run the injector\n");
        return 0;
    }
    if (!ResolveLuaApi(lua)) {
        Log("[loader] error: lua51.dll is missing required exports\n");
        return 0;
    }
    g_armed_at = GetTickCount64();
    if (!PatchAllModules()) {
        Log("[loader] error: no loaded module imports lua_pcall from lua51.dll\n");
        return 0;
    }
    Log("[loader] armed, waiting for the game script environment\n");
    return 0;
}

}

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_self = module;
        DisableThreadLibraryCalls(module);
        HANDLE thread = CreateThread(nullptr, 0, ArmThread, nullptr, 0, nullptr);
        if (thread) CloseHandle(thread);
    }
    return TRUE;
}
