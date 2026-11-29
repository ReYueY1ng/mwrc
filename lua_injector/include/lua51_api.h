#pragma once

#include <cstddef>

typedef struct lua_State lua_State;

typedef int (*luaL_loadbuffer_t)(lua_State* L, const char* buff, size_t sz, const char* name);
typedef int (*lua_pcall_t)(lua_State* L, int nargs, int nresults, int errfunc);
typedef int (*lua_gettop_t)(lua_State* L);
typedef void (*lua_settop_t)(lua_State* L, int idx);
typedef int (*lua_checkstack_t)(lua_State* L, int extra);
typedef const char* (*lua_tolstring_t)(lua_State* L, int idx, size_t* len);
typedef void (*lua_pushlstring_t)(lua_State* L, const char* s, size_t len);
typedef void (*lua_pushnumber_t)(lua_State* L, double n);
typedef void (*lua_createtable_t)(lua_State* L, int narr, int nrec);
typedef void (*lua_setfield_t)(lua_State* L, int idx, const char* k);
typedef int (*lua_type_t)(lua_State* L, int idx);
typedef void (*lua_getfield_t)(lua_State* L, int idx, const char* k);
typedef void (*lua_pushnil_t)(lua_State* L);
typedef void (*lua_insert_t)(lua_State* L, int idx);
typedef void (*lua_pushcclosure_t)(lua_State* L, int (*fn)(lua_State*), int n);

#define LUA_OK 0
#define LUA_ERRRUN 2
#define LUA_GLOBALSINDEX (-10002)

#define LUA_TSTRING 4
#define LUA_TTABLE 5
#define LUA_TFUNCTION 6

struct LuaApi {
    luaL_loadbuffer_t loadbuffer = nullptr;
    lua_pcall_t pcall = nullptr;
    lua_gettop_t gettop = nullptr;
    lua_settop_t settop = nullptr;
    lua_checkstack_t checkstack = nullptr;
    lua_tolstring_t tolstring = nullptr;
    lua_pushlstring_t pushlstring = nullptr;
    lua_pushnumber_t pushnumber = nullptr;
    lua_createtable_t createtable = nullptr;
    lua_setfield_t setfield = nullptr;
    lua_type_t type = nullptr;
    lua_getfield_t getfield = nullptr;
    lua_pushnil_t pushnil = nullptr;
    lua_insert_t insert = nullptr;
    lua_pushcclosure_t pushcclosure = nullptr;
};
