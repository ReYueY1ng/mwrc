#include <windows.h>
#include <psapi.h>
#include <shlobj.h>
#include <tlhelp32.h>

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

namespace {

struct Target {
    DWORD pid;
    std::wstring name;
};

std::wstring DirectoryOf(HMODULE module) {
    wchar_t path[MAX_PATH];
    DWORD len = GetModuleFileNameW(module, path, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) return std::wstring();
    std::wstring full(path, len);
    size_t slash = full.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring() : full.substr(0, slash + 1);
}

std::wstring BaseNameOf(const std::wstring& path) {
    size_t slash = path.find_last_of(L"\\/");
    return slash == std::wstring::npos ? path : path.substr(slash + 1);
}

std::wstring StemOf(const std::wstring& path) {
    std::wstring base = BaseNameOf(path);
    size_t dot = base.find_last_of(L'.');
    return dot == std::wstring::npos ? base : base.substr(0, dot);
}

bool IsModuleLoaded(DWORD pid, const std::wstring& base_name) {
    HANDLE process = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, pid);
    if (!process) return false;
    HMODULE modules[1024];
    DWORD needed = 0;
    bool found = false;
    if (EnumProcessModulesEx(process, modules, sizeof(modules), &needed, LIST_MODULES_ALL)) {
        DWORD count = needed / sizeof(HMODULE);
        if (count > 1024) count = 1024;
        for (DWORD i = 0; i < count && !found; ++i) {
            wchar_t name[MAX_PATH];
            if (GetModuleBaseNameW(process, modules[i], name, MAX_PATH) == 0) continue;
            if (_wcsicmp(name, base_name.c_str()) == 0) found = true;
        }
    }
    CloseHandle(process);
    return found;
}

std::wstring MakeUniqueCopy(const std::wstring& loader, std::wstring* error) {
    std::wstring dir = DirectoryOf(nullptr);
    size_t slash = loader.find_last_of(L"\\/");
    if (slash != std::wstring::npos) dir = loader.substr(0, slash + 1);
    std::wstring stem = StemOf(loader);
    for (int index = 2; index < 1000; ++index) {
        std::wstring candidate = dir + stem + L"_" + std::to_wstring(index) + L".dll";
        if (GetFileAttributesW(candidate.c_str()) != INVALID_FILE_ATTRIBUTES) continue;
        if (CopyFileW(loader.c_str(), candidate.c_str(), TRUE)) return candidate;
        *error = L"无法创建 loader 副本 " + candidate + L" (" + std::to_wstring(GetLastError()) + L")";
        return std::wstring();
    }
    *error = L"找不到可用的 loader 副本文件名";
    return std::wstring();
}

std::vector<Target> ListProcesses() {
    std::vector<Target> out;
    HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) return out;
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (Process32FirstW(snapshot, &entry)) {
        do {
            Target target;
            target.pid = entry.th32ProcessID;
            target.name = entry.szExeFile;
            out.push_back(target);
        } while (Process32NextW(snapshot, &entry));
    }
    CloseHandle(snapshot);
    return out;
}

bool FindByName(const std::wstring& name, DWORD* pid) {
    for (const Target& target : ListProcesses()) {
        if (_wcsicmp(target.name.c_str(), name.c_str()) == 0) {
            *pid = target.pid;
            return true;
        }
    }
    return false;
}

bool FindByPid(DWORD pid, Target* target) {
    for (const Target& candidate : ListProcesses()) {
        if (candidate.pid == pid) {
            *target = candidate;
            return true;
        }
    }
    return false;
}

bool IsCandidate(const std::wstring& name) {
    return name.find(L"mini") != std::wstring::npos || name.find(L"noace") != std::wstring::npos ||
           name.find(L"iworld") != std::wstring::npos;
}

void PrintCandidates() {
    for (const Target& target : ListProcesses()) {
        if (IsCandidate(target.name)) {
            std::printf("  pid %-8lu %ls\n", (unsigned long)target.pid, target.name.c_str());
        }
    }
}

bool IsTarget64Bit(HANDLE process, bool* is64) {
    BOOL wow64 = FALSE;
    if (!IsWow64Process(process, &wow64)) return false;
    *is64 = (wow64 == FALSE);
    return true;
}

std::wstring AskForDll() {
    OPENFILENAMEW ofn{};
    wchar_t path[MAX_PATH] = L"MwrcLoader.dll";
    ofn.lStructSize = sizeof(ofn);
    ofn.lpstrFilter = L"Loader DLL (*.dll)\0*.dll\0";
    ofn.lpstrFile = path;
    ofn.nMaxFile = MAX_PATH;
    ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST;
    ofn.lpstrDefExt = L"dll";
    return GetOpenFileNameW(&ofn) ? std::wstring(path) : std::wstring();
}

bool Inject(DWORD pid, const std::wstring& dll_path, std::wstring* error) {
    HANDLE process = OpenProcess(PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION |
                                     PROCESS_VM_WRITE | PROCESS_VM_READ,
                                 FALSE, pid);
    if (!process) {
        *error = L"OpenProcess 失败 (" + std::to_wstring(GetLastError()) + L")，请用启动游戏的同一用户运行";
        return false;
    }

    bool target64 = false;
    if (!IsTarget64Bit(process, &target64)) {
        *error = L"IsWow64Process 失败 (" + std::to_wstring(GetLastError()) + L")";
        CloseHandle(process);
        return false;
    }
    bool injector64 = sizeof(void*) == 8;
    if (target64 != injector64) {
        CloseHandle(process);
        *error = target64 ? L"目标进程是 64 位，本注入器是 32 位，请用 x64 构建"
                          : L"目标进程是 32 位，本注入器是 64 位；当前客户端和本仓库都只支持 x64";
        return false;
    }

    const size_t bytes = (dll_path.size() + 1) * sizeof(wchar_t);
    void* remote = VirtualAllocEx(process, nullptr, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!remote) {
        *error = L"VirtualAllocEx 失败 (" + std::to_wstring(GetLastError()) + L")";
        CloseHandle(process);
        return false;
    }
    if (!WriteProcessMemory(process, remote, dll_path.c_str(), bytes, nullptr)) {
        *error = L"WriteProcessMemory 失败 (" + std::to_wstring(GetLastError()) + L")";
        VirtualFreeEx(process, remote, 0, MEM_RELEASE);
        CloseHandle(process);
        return false;
    }

    HMODULE kernel32 = GetModuleHandleW(L"kernel32.dll");
    FARPROC load_library = kernel32 ? GetProcAddress(kernel32, "LoadLibraryW") : nullptr;
    if (!load_library) {
        *error = L"无法解析 LoadLibraryW";
        VirtualFreeEx(process, remote, 0, MEM_RELEASE);
        CloseHandle(process);
        return false;
    }

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wcast-function-type"
    HANDLE thread = CreateRemoteThread(process, nullptr, 0, (LPTHREAD_START_ROUTINE)load_library, remote, 0, nullptr);
#pragma GCC diagnostic pop
    if (!thread) {
        *error = L"CreateRemoteThread 失败 (" + std::to_wstring(GetLastError()) + L")";
        VirtualFreeEx(process, remote, 0, MEM_RELEASE);
        CloseHandle(process);
        return false;
    }

    bool ok = WaitForSingleObject(thread, 30000) == WAIT_OBJECT_0;
    DWORD module = 0;
    if (!ok) {
        *error = L"远程 LoadLibraryW 超时";
    } else if (!GetExitCodeThread(thread, &module) || module == 0) {
        *error = L"远程 LoadLibraryW 返回 NULL：loader 被拒绝加载（架构不符或缺少依赖）";
        ok = false;
    }

    CloseHandle(thread);
    VirtualFreeEx(process, remote, 0, MEM_RELEASE);
    CloseHandle(process);
    return ok;
}

std::string ReadNewLines(const std::wstring& path, size_t* offset) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return std::string();
    LARGE_INTEGER size{};
    std::string chunk;
    if (GetFileSizeEx(file, &size)) {
        if ((size_t)size.QuadPart < *offset) *offset = 0;
        if ((size_t)size.QuadPart > *offset) {
            LARGE_INTEGER at{};
            at.QuadPart = (LONGLONG)*offset;
            if (SetFilePointerEx(file, at, nullptr, FILE_BEGIN)) {
                chunk.resize((size_t)(size.QuadPart - (LONGLONG)*offset));
                DWORD read = 0;
                if (ReadFile(file, &chunk[0], (DWORD)chunk.size(), &read, nullptr)) {
                    chunk.resize(read);
                    *offset += read;
                } else {
                    chunk.clear();
                }
            }
        }
    }
    CloseHandle(file);
    return chunk;
}

size_t FileSizeOf(const std::wstring& path) {
    WIN32_FILE_ATTRIBUTE_DATA info{};
    if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &info)) return 0;
    return ((size_t)info.nFileSizeHigh << 32) | (size_t)info.nFileSizeLow;
}

void StreamLog(const std::wstring& path, size_t start_offset, DWORD budget_ms) {
    std::printf("等待 loader 日志: %ls\n", path.c_str());
    size_t offset = start_offset;
    DWORD waited = 0;
    bool saw_outcome = false;
    bool saw_armed = false;
    while (waited < budget_ms && !saw_outcome) {
        std::string text = ReadNewLines(path, &offset);
        if (!text.empty()) {
            std::fputs(text.c_str(), stdout);
            std::fflush(stdout);
            if (text.find("payload ok") != std::string::npos ||
                text.find("payload error") != std::string::npos ||
                text.find("error:") != std::string::npos) {
                saw_outcome = true;
            }
            if (text.find("armed") != std::string::npos) saw_armed = true;
        }
        if (saw_outcome) break;
        Sleep(200);
        waited += 200;
    }
    if (!saw_outcome && saw_armed) {
        std::printf("\nloader 已挂载，正在等待游戏脚本环境。进入游戏世界后脚本会自动执行，结果写入上面的日志。\n");
    } else if (!saw_outcome) {
        std::printf("\n超时：日志中没有 loader 输出，请确认 DLL 真的被 LoadLibrary 加载。\n");
    }
}

void PrintUsage() {
    std::printf("用法: Injector.exe [选项] [进程名] [loader.dll] [payload.lua]\n");
    std::printf("      Injector.exe --pid <pid> [loader.dll] [payload.lua]\n");
    std::printf("  进程名      默认 noace.exe（找不到时尝试 iworldpc.exe / minigameapp.exe）\n");
    std::printf("  loader.dll  默认与本程序同目录的 MwrcLoader.dll\n");
    std::printf("  payload.lua 默认与 loader 同目录的 inject.lua\n");
    std::printf("选项:\n");
    std::printf("  --pid <n>       目标进程 PID；给出后位置参数从 loader.dll 开始（环境变量 MWRC_INJECT_PID）\n");
    std::printf("  --host <h>      服务器地址，默认 127.0.0.1        （环境变量 MWRC_CONNECT_HOST）\n");
    std::printf("  --port <p>      服务器端口，默认 11455            （环境变量 MWRC_CONNECT_PORT）\n");
    std::printf("  --token <t>     服务器 token，默认空              （环境变量 MWRC_CONNECT_TOKEN）\n");
    std::printf("  --script <f>    payload 路径                      （环境变量 MWRC_INJECT_SCRIPT）\n");
    std::printf("  --wait-ms <n>   注入后等 payload 结果的时间，默认 30000（环境变量 MWRC_INJECT_WAIT_MS）\n");
    std::printf("  --fresh         即使 loader 已加载过，也另拷一份唯一命名的副本再注入\n");
    std::printf("优先级: 命令行 > 环境变量 > 默认值\n");
    std::printf("无参数运行时进入交互模式，会列出候选进程并弹出 DLL 选择框。\n");
}

bool FileExists(const std::wstring& path) { return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES; }

std::wstring ReadLine() {
    std::wstring line;
    wchar_t buf[512];
    if (!std::fgetws(buf, 512, stdin)) return std::wstring();
    line = buf;
    while (!line.empty() && (line.back() == L'\n' || line.back() == L'\r')) line.pop_back();
    return line;
}

// --- connection config ------------------------------------------------------
// The loader runs inside a process this injector did not start, so it inherits
// none of our environment. The values travel in a small JSON file next to the
// loader, which the loader reads before it arms. Nothing is spliced into Lua
// source: the loader builds a Lua table from these values and the boot chunk
// rawsets it as _G.MWRC_CONFIG. That file holds the token in clear text, so it is
// as sensitive as the token itself and is never committed.
struct ConnectConfig {
    std::wstring host = L"127.0.0.1";
    unsigned int port = 11455;
    std::wstring token;
    unsigned int protocol = 1;
    std::wstring script;
};

std::wstring ReadEnv(const wchar_t* name) {
    wchar_t value[1024];
    DWORD len = GetEnvironmentVariableW(name, value, 1024);
    return len > 0 && len < 1024 ? std::wstring(value, len) : std::wstring();
}

std::wstring EnvOr(const wchar_t* name, const wchar_t* fallback) {
    std::wstring value = ReadEnv(name);
    return value.empty() ? std::wstring(fallback) : value;
}

std::wstring EnvPathName(const wchar_t* name, const std::wstring& fallback) {
    std::wstring value = ReadEnv(name);
    return value.empty() ? fallback : value;
}

std::string WideToUtf8(const std::wstring& text) {
    if (text.empty()) return std::string();
    int size = WideCharToMultiByte(CP_UTF8, 0, text.data(), (int)text.size(), nullptr, 0, nullptr, nullptr);
    if (size <= 0) return std::string();
    std::string out((size_t)size, '\0');
    WideCharToMultiByte(CP_UTF8, 0, text.data(), (int)text.size(), &out[0], size, nullptr, nullptr);
    return out;
}

std::string JsonQuote(const std::wstring& text) {
    std::string out = "\"";
    for (char ch : WideToUtf8(text)) {
        if (ch == '"' || ch == '\\') {
            out.push_back('\\');
            out.push_back(ch);
        } else if ((unsigned char)ch < 0x20) {
            char escape[8];
            std::snprintf(escape, sizeof(escape), "\\u%04x", (unsigned)(unsigned char)ch);
            out += escape;
        } else {
            out.push_back(ch);
        }
    }
    out.push_back('"');
    return out;
}

bool WriteConnectConfig(const std::wstring& path, const ConnectConfig& config, std::wstring* error) {
    std::string json = "{\n";
    json += "  \"host\": " + JsonQuote(config.host) + ",\n";
    json += "  \"port\": " + std::to_string(config.port) + ",\n";
    json += "  \"token\": " + JsonQuote(config.token) + ",\n";
    json += "  \"protocol\": " + std::to_string(config.protocol) + ",\n";
    json += "  \"script\": " + JsonQuote(config.script) + "\n";
    json += "}\n";
    std::wstring temporary = path + L".tmp";
    HANDLE file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        *error = L"无法写入 " + temporary + L" (" + std::to_wstring(GetLastError()) + L")";
        return false;
    }
    DWORD written = 0;
    bool ok = WriteFile(file, json.data(), (DWORD)json.size(), &written, nullptr) && written == json.size();
    CloseHandle(file);
    if (!ok) {
        DeleteFileW(temporary.c_str());
        *error = L"写入 " + temporary + L" 失败 (" + std::to_wstring(GetLastError()) + L")";
        return false;
    }
    if (!MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        DeleteFileW(temporary.c_str());
        *error = L"替换 " + path + L" 失败 (" + std::to_wstring(GetLastError()) + L")";
        return false;
    }
    return true;
}

bool ParseNumber(const std::wstring& text, unsigned int minimum, unsigned int maximum, unsigned int* out) {
    if (text.empty() || text.find_first_not_of(L"0123456789") != std::wstring::npos) return false;
    unsigned long value = wcstoul(text.c_str(), nullptr, 10);
    if (value < minimum || value > maximum) return false;
    *out = (unsigned int)value;
    return true;
}

std::string RedactedTokenForLog(const std::wstring& token) {
    if (token.empty()) return "(empty)";
    return WideToUtf8(token.substr(0, 4)) + "\xe2\x80\xa6";
}

}

int wmain(int argc, wchar_t** argv) {
    bool force_fresh = false;
    bool pid_given = false;
    unsigned int pid_option = 0;
    std::wstring host_option;
    std::wstring port_option;
    std::wstring token_option;
    std::wstring script_option;
    unsigned int wait_ms = 30000;
    bool wait_ms_given = false;
    std::vector<std::wstring> args;

    for (int i = 1; i < argc; ++i) {
        std::wstring arg = argv[i];
        auto next = [&](const wchar_t* option) -> std::wstring {
            if (i + 1 >= argc) {
                std::printf("%ls 需要一个参数\n", option);
                PrintUsage();
                std::exit(2);
            }
            return argv[++i];
        };
        if (arg == L"-h" || arg == L"--help") {
            PrintUsage();
            return 0;
        }
        if (arg == L"--fresh") {
            force_fresh = true;
            continue;
        }
        if (arg == L"--pid") {
            std::wstring text = next(L"--pid");
            if (!ParseNumber(text, 1, 0xFFFFFFFFu, &pid_option)) {
                std::printf("--pid 需要 1..4294967295 的整数，收到 %ls\n", text.c_str());
                return 2;
            }
            pid_given = true;
            continue;
        }
        if (arg == L"--host") {
            host_option = next(L"--host");
            continue;
        }
        if (arg == L"--port") {
            port_option = next(L"--port");
            continue;
        }
        if (arg == L"--token") {
            token_option = next(L"--token");
            continue;
        }
        if (arg == L"--script") {
            script_option = next(L"--script");
            continue;
        }
        if (arg == L"--wait-ms") {
            std::wstring text = next(L"--wait-ms");
            if (!ParseNumber(text, 1, 1800000, &wait_ms)) {
                std::printf("--wait-ms 需要 1..1800000 的整数，收到 %ls\n", text.c_str());
                return 2;
            }
            wait_ms_given = true;
            continue;
        }
        if (!arg.empty() && arg[0] == L'-') {
            std::printf("未知选项: %ls\n", arg.c_str());
            PrintUsage();
            return 2;
        }
        args.push_back(arg);
    }

    // Empty option string means the flag was absent, so the precedence below is
    // literally command line > environment > default.
    ConnectConfig config;
    config.host = host_option.empty() ? EnvOr(L"MWRC_CONNECT_HOST", L"127.0.0.1") : host_option;
    if (port_option.empty()) {
        std::wstring env_port = ReadEnv(L"MWRC_CONNECT_PORT");
        if (!env_port.empty() && !ParseNumber(env_port, 1, 65535, &config.port)) {
            std::printf("MWRC_CONNECT_PORT 不是 1..65535 的整数: %ls\n", env_port.c_str());
            return 2;
        }
    } else if (!ParseNumber(port_option, 1, 65535, &config.port)) {
        std::printf("--port 需要 1..65535 的整数，收到 %ls\n", port_option.c_str());
        return 2;
    }
    config.token = token_option.empty() ? ReadEnv(L"MWRC_CONNECT_TOKEN") : token_option;
    if (script_option.empty()) script_option = ReadEnv(L"MWRC_INJECT_SCRIPT");
    if (!wait_ms_given) {
        unsigned int env_wait = 0;
        if (ParseNumber(ReadEnv(L"MWRC_INJECT_WAIT_MS"), 1, 1800000, &env_wait)) wait_ms = env_wait;
    }

    const int positional = (int)args.size();

    std::wstring process_name;
    std::wstring loader;
    bool loader_given = false;
    if (pid_given) {
        loader_given = positional > 0;
        loader = loader_given ? args[0] : DirectoryOf(nullptr) + L"MwrcLoader.dll";
        if (script_option.empty() && positional > 1) script_option = args[1];
    } else {
        process_name = positional > 0 ? args[0] : L"noace.exe";
        loader_given = positional > 1;
        loader = loader_given ? args[1] : DirectoryOf(nullptr) + L"MwrcLoader.dll";
        if (script_option.empty() && positional > 2) script_option = args[2];
    }

    // The environment PID is a default for --pid; an explicit process-name
    // positional is command line and therefore wins over it.
    if (!pid_given && positional == 0) {
        std::wstring env_pid = ReadEnv(L"MWRC_INJECT_PID");
        if (!env_pid.empty()) {
            unsigned int parsed = 0;
            if (!ParseNumber(env_pid, 1, 0xFFFFFFFFu, &parsed)) {
                std::printf("MWRC_INJECT_PID 不是 1..4294967295 的整数: %ls\n", env_pid.c_str());
                return 2;
            }
            pid_option = parsed;
            pid_given = true;
        }
    }

    if (positional == 0 && !pid_given) {
        std::printf("候选进程:\n");
        PrintCandidates();
        std::printf("目标进程名或 pid [%ls]: ", process_name.c_str());
        std::fflush(stdout);
        std::wstring input = ReadLine();
        if (!input.empty()) {
            unsigned int typed_pid = 0;
            if (ParseNumber(input, 1, 0xFFFFFFFFu, &typed_pid)) {
                pid_option = typed_pid;
                pid_given = true;
            } else {
                process_name = input;
            }
        }
    }

    if (!FileExists(loader)) {
        if (loader_given) {
            std::printf("找不到 loader: %ls\n", loader.c_str());
            return 1;
        }
        std::wstring picked = AskForDll();
        if (picked.empty()) {
            std::printf("找不到 loader: %ls\n", loader.c_str());
            PrintUsage();
            return 1;
        }
        loader = picked;
    }

    DWORD pid = 0;
    if (pid_given) {
        Target target{};
        if (!FindByPid((DWORD)pid_option, &target)) {
            std::printf("未找到 pid %u。当前候选:\n", pid_option);
            PrintCandidates();
            return 1;
        }
        pid = target.pid;
        process_name = target.name;
    } else {
        if (!FindByName(process_name, &pid) && positional == 0) {
            for (const wchar_t* fallback : {L"iworldpc.exe", L"minigameapp.exe"}) {
                if (FindByName(fallback, &pid)) {
                    process_name = fallback;
                    break;
                }
            }
        }
        if (pid == 0) {
            std::printf("未找到进程 %ls。当前候选:\n", process_name.c_str());
            PrintCandidates();
            return 1;
        }
    }

    const std::wstring loader_dir = loader.substr(0, loader.find_last_of(L"\\/") + 1);

    if (!script_option.empty()) {
        wchar_t absolute[MAX_PATH];
        if (GetFullPathNameW(script_option.c_str(), MAX_PATH, absolute, nullptr) > 0) {
            script_option.assign(absolute);
        }
        if (!FileExists(script_option)) {
            std::printf("找不到注入脚本: %ls\n", script_option.c_str());
            return 1;
        }
        config.script = script_option;
    }

    std::printf("目标进程: %ls (pid %lu)\nloader: %ls\n", process_name.c_str(), (unsigned long)pid, loader.c_str());
    std::printf("连接配置: host=%ls port=%u token=%s\n", config.host.c_str(), config.port,
                RedactedTokenForLog(config.token).c_str());

    std::wstring config_path = EnvPathName(L"MWRC_CONNECT_CONFIG", loader_dir + L"mwrc_connect.json");
    std::wstring config_error;
    if (!WriteConnectConfig(config_path, config, &config_error)) {
        std::printf("注入失败: %s\n", WideToUtf8(config_error).c_str());
        return 1;
    }
    std::printf("连接配置文件: %ls\n", config_path.c_str());
    if (!script_option.empty()) std::printf("注入脚本: %ls\n", script_option.c_str());

    wchar_t log_env[MAX_PATH];
    std::wstring log_path = GetEnvironmentVariableW(L"MWRC_LOADER_LOG", log_env, MAX_PATH) > 0
                                ? std::wstring(log_env)
                                : loader_dir + L"mwrc_loader.log";

    const bool already_loaded = IsModuleLoaded(pid, BaseNameOf(loader));
    std::wstring injected = loader;
    if (already_loaded || force_fresh) {
        std::wstring copy_error;
        std::wstring copy = MakeUniqueCopy(loader, &copy_error);
        if (copy.empty()) {
            std::printf("注入失败: %s\n", WideToUtf8(copy_error).c_str());
            return 1;
        }
        if (already_loaded) {
            std::printf("%ls 已经在目标进程里，换用副本 %ls 重新注入\n", BaseNameOf(loader).c_str(),
                        BaseNameOf(copy).c_str());
        } else {
            std::printf("--fresh：用副本 %ls 注入\n", BaseNameOf(copy).c_str());
        }
        injected = copy;
    }

    std::wstring error;
    const size_t log_offset = FileSizeOf(log_path);
    if (!Inject(pid, injected, &error)) {
        std::printf("注入失败: %s\n", WideToUtf8(error).c_str());
        return 1;
    }
    std::printf("DLL 已加载\n");

    StreamLog(log_path, log_offset, wait_ms);
    return 0;
}
