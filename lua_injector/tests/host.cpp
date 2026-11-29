#include <windows.h>

#include <cstdio>
#include <string>

extern "C" {
typedef struct lua_State lua_State;
lua_State* luaL_newstate(void);
void luaL_openlibs(lua_State* L);
int luaL_loadbuffer(lua_State* L, const char* buff, size_t sz, const char* name);
int lua_pcall(lua_State* L, int nargs, int nresults, int errfunc);
int lua_gettop(lua_State* L);
void lua_settop(lua_State* L, int idx);
const char* lua_tolstring(lua_State* L, int idx, size_t* len);
void lua_close(lua_State* L);
}

namespace {

const char kSetup[] =
    "threadpool = { env = { sendprint = function() end } }\n"
    "threadpool.tick = function(self, func, ...) return func(...) end\n"
    "LuaWebSocketMgr = {}\n"
    "ChatContentFrameEvent = function() end\n";

std::string ReadFile(const char* path) {
    std::string out;
    FILE* file = std::fopen(path, "rb");
    if (!file) return out;
    char buffer[4096];
    size_t read = 0;
    while ((read = std::fread(buffer, 1, sizeof(buffer), file)) > 0) out.append(buffer, read);
    std::fclose(file);
    return out;
}

int RunChunk(lua_State* L, const std::string& source, const char* name) {
    if (luaL_loadbuffer(L, source.c_str(), source.size(), name) != 0) {
        std::printf("compile error: %s\n", lua_tolstring(L, -1, nullptr));
        lua_settop(L, 0);
        return 1;
    }
    if (lua_pcall(L, 0, 0, 0) != 0) {
        std::printf("runtime error: %s\n", lua_tolstring(L, -1, nullptr));
        lua_settop(L, 0);
        return 1;
    }
    return 0;
}

}

int wmain(int argc, wchar_t** argv) {
    char setup_path[MAX_PATH] = "host_setup.lua";
    char tick_path[MAX_PATH] = "host_tick.lua";
    if (argc > 1) WideCharToMultiByte(CP_ACP, 0, argv[1], -1, setup_path, MAX_PATH, nullptr, nullptr);
    if (argc > 2) WideCharToMultiByte(CP_ACP, 0, argv[2], -1, tick_path, MAX_PATH, nullptr, nullptr);

    lua_State* L = luaL_newstate();
    if (!L) {
        std::printf("luaL_newstate failed\n");
        return 1;
    }
    luaL_openlibs(L);
    if (RunChunk(L, kSetup, "@host_setup.lua") != 0) return 1;

    std::string extra = ReadFile(setup_path);
    if (!extra.empty() && RunChunk(L, extra, "@host_setup.lua") != 0) return 1;

    std::printf("host ready, pid %lu\n", (unsigned long)GetCurrentProcessId());
    std::fflush(stdout);

    std::string tick_source = ReadFile(tick_path);
    for (int i = 0; i < 80; ++i) {
        int base = lua_gettop(L);
        if (!tick_source.empty()) RunChunk(L, tick_source, "@host_tick.lua");
        lua_settop(L, base);
        Sleep(100);
    }

    lua_close(L);
    return 0;
}
