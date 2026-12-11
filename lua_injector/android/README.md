# lua_injector/android

把 `client/MWRCClient.lua` 注入**正在运行的**迷你世界安卓客户端（arm64），在游戏自己的
Lua 状态里执行。和 Windows 那条路（`Injector.exe` + `MwrcLoader.dll`）目标一致，但机制完全不同：
安卓端没有 `lua51.dll`，也不能依赖 Frida（原版 frida-server 会被反作弊识别，attach 时游戏直接退出）。

仓库只放源码。`libmwrc_android.so`、`injector` 都在本地编译，`build/` 已被 `.gitignore` 忽略。

## 这个方案改了什么

| 项 | 做法 |
| --- | --- |
| 进入进程 | `ptrace(PTRACE_ATTACH)` + 在目标上下文里调用一次 `dlopen(<so>)`，没有 mmap、没有 shellcode、没有远端 syscall |
| 找 Lua | `dlsym(RTLD_DEFAULT, "lua_pcall")`；LuaJIT 和整套 Lua 5.1 C API 都由 `liblibGameApp.so` 全局导出 |
| 钩子 | 在 `lua_pcall` 入口写**一条 4 字节 `b`**（4 对齐存储，aarch64 上是原子的），跳到 ±128 MiB 内 mmap 出来的一页 |
| 语义 | 那一页先回放被替换的指令，再跳回 `lua_pcall+4`，调用方看到的寄存器和栈完全不变 |
| 触发 | 钩子先调用原函数，再每 8 次探测一次 `threadpool.work` / `LuaWebSocketMgr.openLuaWebSocket` / `AccountManager.getUin`；三个齐了才动手 |
| 执行 | 用 `luaL_loadbuffer` 编译 bundle，`rawset(_G, "MWRC_CONFIG", cfg)`、发布 `MWRC.loadstring`，交给 `threadpool.work` 跑一次 |
| 收尾 | 跑完把**所有**被改的入口写回原字节，永久退出 |

payload 外面包了 `xpcall` + `debug.traceback`，脚本报错只进日志，不会把异常抛进游戏主循环。

## 两个必须知道的坑

### 1. 游戏把 `liblibGameApp.so` 映射了两份

同一份文件在进程里出现两次（链接器加载的一份 + 引擎自己的一份），两份都是
`MAP_PRIVATE` 文件映射，改一份不影响另一份。`dlsym` 返回的是链接器那份，而引擎执行的是另一份：

```
# 只补 dlsym 地址时的现象：注入成功、日志正常、钩子永远不触发
[mwrc] patched copy 0 site=0x6fa3d6020c ...
# 按文件偏移补全部副本后：
[mwrc] patched copy 0 site=0x6fa3d6020c ...
[mwrc] patched copy 1 site=0x75acb1320c ...
[mwrc] script env ready (copy 1), running payload
```

所以 `install_hook()` 先从 `/proc/self/maps` 把 `lua_pcall` 的地址换算成**文件偏移**，再给同一文件
所有覆盖该偏移的可执行映射各打一条 `b`，每个站点配自己的近页 trampoline。

### 2. `/data/local/tmp` 不能 dlopen

安卓 SELinux 把 `/data/local/tmp` 标成 `shell_data_file`，app 进程从那 `dlopen` 会得到：

```
dlopen failed: library ".../libmwrc_android.so" ... couldn't map ... Permission denied
```

把 `.so` 放进**游戏自己的私有目录**（`/data/data/<包名>/files/`，`app_data_file`）就能加载。
日志默认也写在那里：loader 读 `/proc/self/cmdline` 取包名拼出
`/data/data/<包名>/files/mwrc_android.log`，可以用环境变量 `MWRC_ANDROID_LOG` 覆盖。

## 构建

需要 Termux 里的 `clang`（或 NDK 的 aarch64 clang）和 `python3`。先生成头部（把当前
`client/MWRCClient.lua`、`config.json` 里的 host/port/token 编进去）：

```bash
python lua_injector/android/build_loader.py            # 读 config.json
python lua_injector/android/build_loader.py --port 11455 --token <token>
python lua_injector/android/build_loader.py --token-file ~/token.txt --output /tmp/mwrc_payload.h
```

产物 `lua_injector/android/build/mwrc_payload.h`，token 不会打印到 stdout。

```bash
cd lua_injector/android
clang --target=aarch64-linux-android24 -shared -fPIC -O2 \
      -I build -o build/libmwrc_android.so loader.c -ldl
clang --target=aarch64-linux-android24 -O2 -o build/injector injector.c
```

> `loader.c` 里 `handler_c` / `stub_entry` / `run_payload` 标了 `used`/`noinline`：
> 它们只被内联汇编或函数指针引用，少了这些标记 `-O2` 会把它们和 payload 一起丢掉，
> 产物会从 ~90 KB 缩到 ~13 KB 并且链接出一个未定义的 `handler_c`。

## 使用

```bash
# 1. 游戏进到登录界面/世界里之后，取 pid
su -c 'pidof com.minitech.miniworld'

# 2. 放进游戏私有目录（换文件名，见下）
su -c 'cp build/libmwrc_android.so /data/data/com.minitech.miniworld/files/libmwrc_android_1.so'

# 3. 注入
su -c 'build/injector <pid> /data/data/com.minitech.miniworld/files/libmwrc_android_1.so'

# 4. 看日志；服务端应出现 client connected 和 [Init] uin: ...
su -c 'cat /data/data/com.minitech.miniworld/files/mwrc_android.log'
```

注入器会打印 `dlopen=... stopped_sig=... handle=...`；`handle` 非 0 表示 `dlopen` 成功，
为 0 时会自动再调一次 `dlerror` 把原因打出来。

### 重新注入要换文件名

`dlopen` 对同一路径只加引用计数，构造函数不会再跑。重编之后换个名字
（`libmwrc_android_2.so`、`_3`……）再注入即可。旧文件可以删，已经在进程里的那份不受影响。
游戏重启后要重新注入。

## 排错

| 日志 | 含义 |
| --- | --- |
| `dlopen failed ... Permission denied` | `.so` 在 `/data/local/tmp` 或别的 app 读不到的目录 |
| `lua C API incomplete` | 目标进程里没有全局导出的 Lua 5.1 C API（不是这个游戏，或注入太早） |
| `cannot map lua_pcall to a file offset` | `lua_pcall` 不在任何文件映射里（静态链接的宿主，或符号被隐藏） |
| `N lua_pcall copies patched` 之后没有 `script env ready` | 游戏还没进脚本环境，或只补到了错误的副本；确认补丁数 ≥ 2 |
| `script env ready` 但没有 `boot ok` | payload 编译/执行出错，下一行会带 traceback |
| `MWRC_CONFIG not published; global writes are blocked` | 全局表被锁，客户端插件和 `/loadstring` 会失效（主流程仍可跑） |
| 服务端没有 `client connected` | 检查 `MWRC_CONFIG host/port/token`；同一进程里重复注入时旧 socket 可能仍占着连接，重启游戏最干净 |

## 已验证的完整链路

真机（arm64 Android 14，KernelSU root）、游戏 1.61.0：

```
[mwrc] constructor pid=18331 base=0x75c952d000
[mwrc] lua_pcall=0x6fae95620c
[mwrc] patched copy 0 site=0x6fae95620c ...
[mwrc] patched copy 1 site=0x75d3c2d20c ...
[mwrc] 2 lua_pcall copies patched
[mwrc] script env ready (copy 1), running payload
[payload] MWRC_CONFIG host=127.0.0.1 port=11455 protocol=1 token_len=43
[payload] payload ran on a threadpool worker
[mwrc] boot ok: payload ok
[mwrc] all lua_pcall entries restored
```

服务端：

```
client 127.0.0.1:39168 connected
[Init] uin: 273640665
/loadstring return 40 + 2  ->  { [1] = true, [2] = 42 }
```

## 边界

这里没有、也不打算有反作弊绕过：唯一的改动是 `lua_pcall` 入口的 4 个字节，payload 跑完立即恢复，
不 hook 检测函数、不隐藏 `TracerPid`、不 patch 反作弊模块。attach 期间 `/proc/<pid>/status` 里能看到
`TracerPid`，这是 `ptrace` 的固有可能。只在你有权调试的设备和账号上使用。
