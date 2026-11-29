cmake_minimum_required(VERSION 3.16)
project(LuaInjector LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(NOT CMAKE_SYSTEM_NAME STREQUAL "Windows")
    message(FATAL_ERROR "cross-compile with -DCMAKE_TOOLCHAIN_FILE=toolchain-mingw64.cmake")
endif()

option(MWRC_BUILD_TEST_HOST "Build the wine test host that exercises the loader" OFF)

set(INCLUDE_DIR ${CMAKE_SOURCE_DIR}/include)

add_library(MwrcLoader SHARED src/loader/dllmain.cpp)
set_target_properties(MwrcLoader PROPERTIES PREFIX "")
target_include_directories(MwrcLoader PRIVATE ${INCLUDE_DIR})
target_link_libraries(MwrcLoader PRIVATE kernel32 psapi)
target_compile_options(MwrcLoader PRIVATE -O2 -Wall -Wextra -fno-exceptions)
target_link_options(MwrcLoader PRIVATE -static -s)

add_executable(Injector src/injector/main.cpp)
target_include_directories(Injector PRIVATE ${INCLUDE_DIR})
target_link_libraries(Injector PRIVATE kernel32 psapi comdlg32 shell32 user32)
target_compile_options(Injector PRIVATE -O2 -Wall -Wextra -municode -fno-exceptions)
target_link_options(Injector PRIVATE -static -municode -s)

if(MWRC_BUILD_TEST_HOST)
    add_executable(TestHost tests/host.cpp)
    if(NOT DEFINED MWRC_LUA51_IMPLIB)
        message(FATAL_ERROR "MWRC_BUILD_TEST_HOST needs -DMWRC_LUA51_IMPLIB=<path to liblua51.a built from the game dll>")
    endif()
    target_link_libraries(TestHost PRIVATE ${MWRC_LUA51_IMPLIB})
    target_compile_options(TestHost PRIVATE -O2 -municode)
    target_link_options(TestHost PRIVATE -municode)
endif()

install(TARGETS MwrcLoader Injector RUNTIME DESTINATION . LIBRARY DESTINATION .)
install(FILES scripts/inject.lua DESTINATION .)
