// Minimal aarch64 Android library injector.
//
// ptrace-attach, find libdl.so's dlopen in the target via /proc/PID/maps + the
// on-disk ELF, drop the path onto the target stack, point pc at dlopen with
// lr = 0, run it, read the returned handle, restore every register, detach.
// No mmap, no shellcode, no remote syscalls: just one normal function call in
// the target's own context.
#define _GNU_SOURCE
#include <elf.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ptrace.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef NT_PRSTATUS
#define NT_PRSTATUS 1
#endif

struct user_regs_a64 {
    uint64_t x[31];
    uint64_t sp;
    uint64_t pc;
    uint64_t pstate;
};

static int get_regs(pid_t pid, struct user_regs_a64* regs) {
    struct iovec iov = { regs, sizeof(*regs) };
    return ptrace(PTRACE_GETREGSET, pid, (void*)(uintptr_t)NT_PRSTATUS, &iov);
}

static int set_regs(pid_t pid, const struct user_regs_a64* regs) {
    struct iovec iov = { (void*)regs, sizeof(*regs) };
    return ptrace(PTRACE_SETREGSET, pid, (void*)(uintptr_t)NT_PRSTATUS, &iov);
}

static int peek(pid_t pid, uint64_t addr, uint64_t* out) {
    errno = 0;
    long v = ptrace(PTRACE_PEEKDATA, pid, (void*)(uintptr_t)addr, 0);
    if (v == -1 && errno) return -1;
    *out = (uint64_t)v;
    return 0;
}

static int poke(pid_t pid, uint64_t addr, uint64_t value) {
    return ptrace(PTRACE_POKEDATA, pid, (void*)(uintptr_t)addr, (void*)(uintptr_t)value);
}

// Writes len bytes at addr with read-modify-write on 8-byte words.
static int write_bytes(pid_t pid, uint64_t addr, const void* src, size_t len) {
    const unsigned char* in = src;
    size_t done = 0;
    while (done < len) {
        uint64_t cur = addr + done;
        uint64_t base = cur & ~7ULL;
        size_t skip = (size_t)(cur - base);
        uint64_t word = 0;
        if (peek(pid, base, &word) != 0) return -1;
        unsigned char* bytes = (unsigned char*)&word;
        for (size_t i = skip; i < 8 && done < len; ++i, ++done) bytes[i] = in[done];
        if (poke(pid, base, word) != 0) return -1;
    }
    return 0;
}

static char* map_path_for(pid_t pid, uint64_t addr, uint64_t* start, uint64_t* end) {
    char path[64];
    snprintf(path, sizeof(path), "/proc/%d/maps", (int)pid);
    FILE* fp = fopen(path, "r");
    if (!fp) return NULL;
    char line[1024];
    char* found = NULL;
    while (fgets(line, sizeof(line), fp)) {
        unsigned long s, e;
        char perms[8], rest[800] = {0};
        if (sscanf(line, "%lx-%lx %7s %*s %*s %*s %799[^\n]", &s, &e, perms, rest) < 3) continue;
        if (addr < s || addr >= e) continue;
        *start = s;
        *end = e;
        char* p = rest;
        while (*p == ' ') ++p;
        if (*p == '\0') break;
        found = strdup(p);
        break;
    }
    fclose(fp);
    return found;
}

static uint64_t symbol_in_file(const char* path, const char* name) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return 0;
    off_t size = lseek(fd, 0, SEEK_END);
    lseek(fd, 0, SEEK_SET);
    if (size <= 0 || size > (off_t)(64 << 20)) { close(fd); return 0; }
    unsigned char* data = malloc((size_t)size);
    if (!data) { close(fd); return 0; }
    if (read(fd, data, (size_t)size) != size) { free(data); close(fd); return 0; }
    close(fd);

    uint64_t result = 0;
    Elf64_Ehdr* eh = (Elf64_Ehdr*)data;
    if (memcmp(eh->e_ident, ELFMAG, SELFMAG) != 0 || eh->e_ident[EI_CLASS] != ELFCLASS64) {
        free(data);
        return 0;
    }
    Elf64_Phdr* ph = (Elf64_Phdr*)(data + eh->e_phoff);
    uint64_t dyn_off = 0, dyn_size = 0;
    for (int i = 0; i < eh->e_phnum; ++i) {
        if (ph[i].p_type == PT_DYNAMIC) { dyn_off = ph[i].p_offset; dyn_size = ph[i].p_filesz; }
    }
    if (!dyn_off) { free(data); return 0; }
    uint64_t strtab = 0, symtab = 0, symentsz = 24, strsz = 0;
    for (uint64_t off = dyn_off; off + sizeof(Elf64_Dyn) <= dyn_off + dyn_size; off += sizeof(Elf64_Dyn)) {
        Elf64_Dyn* d = (Elf64_Dyn*)(data + off);
        if (d->d_tag == DT_NULL) break;
        if (d->d_tag == DT_STRTAB) strtab = d->d_un.d_ptr;
        if (d->d_tag == DT_SYMTAB) symtab = d->d_un.d_ptr;
        if (d->d_tag == DT_SYMENT) symentsz = d->d_un.d_val;
        if (d->d_tag == DT_STRSZ) strsz = d->d_un.d_val;
    }
    uint64_t sym_off = 0, str_off = 0;
    for (int i = 0; i < eh->e_phnum; ++i) {
        if (ph[i].p_type != PT_LOAD) continue;
        if (symtab >= ph[i].p_vaddr && symtab < ph[i].p_vaddr + ph[i].p_filesz)
            sym_off = ph[i].p_offset + (symtab - ph[i].p_vaddr);
        if (strtab >= ph[i].p_vaddr && strtab < ph[i].p_vaddr + ph[i].p_filesz)
            str_off = ph[i].p_offset + (strtab - ph[i].p_vaddr);
    }
    if (!sym_off || !str_off || !strsz || str_off + strsz > (uint64_t)size) {
        free(data);
        return 0;
    }
    uint64_t cur = sym_off + symentsz;   // skip the reserved null symbol
    while (cur + symentsz <= (uint64_t)size) {
        Elf64_Sym* s = (Elf64_Sym*)(data + cur);
        if (s->st_name == 0 && s->st_value == 0 && s->st_info == 0) break;
        if (s->st_name < strsz) {
            const char* nm = (const char*)(data + str_off + s->st_name);
            if (strcmp(nm, name) == 0 && s->st_value) { result = s->st_value; break; }
        }
        cur += symentsz;
    }
    free(data);
    return result;
}

int main(int argc, char** argv) {
    if (argc < 3) {
        fprintf(stderr,
                "usage: %s <pid> <absolute path to .so>\n"
                "  the .so must be readable by the target app (its own data dir);\n"
                "  SELinux refuses dlopen() from /data/local/tmp\n",
                argv[0]);
        return 64;
    }
    pid_t pid = (pid_t)strtol(argv[1], NULL, 10);
    const char* so = argv[2];
    if (so[0] != '/') { fprintf(stderr, "path must be absolute\n"); return 64; }

    if (ptrace(PTRACE_ATTACH, pid, 0, 0) == -1) { perror("PTRACE_ATTACH"); return 1; }
    int status = 0;
    if (waitpid(pid, &status, 0) == -1) { perror("waitpid"); return 1; }

    char path[64];
    snprintf(path, sizeof(path), "/proc/%d/maps", (int)pid);
    FILE* fp = fopen(path, "r");
    if (!fp) { perror("maps"); ptrace(PTRACE_DETACH, pid, 0, 0); return 1; }
    char line[1024];
    uint64_t dl_base = 0;
    char dl_path[512] = {0};
    while (fgets(line, sizeof(line), fp)) {
        unsigned long s, e;
        unsigned long long off;
        char perms[8], rest[800] = {0};
        if (sscanf(line, "%lx-%lx %7s %llx %*s %*s %799[^\n]", &s, &e, perms, &off, rest) < 5) continue;
        if (off != 0 || !strstr(rest, "libdl.so")) continue;
        dl_base = s;
        strncpy(dl_path, rest, sizeof(dl_path) - 1);
        break;
    }
    fclose(fp);
    if (!dl_base || !dl_path[0]) {
        fprintf(stderr, "libdl.so not found in maps\n");
        ptrace(PTRACE_DETACH, pid, 0, 0);
        return 1;
    }
    uint64_t dlopen_off = symbol_in_file(dl_path, "dlopen");
    if (!dlopen_off) dlopen_off = symbol_in_file(dl_path, "__loader_dlopen");
    uint64_t dlerror_off = symbol_in_file(dl_path, "dlerror");
    if (!dlopen_off) {
        fprintf(stderr, "dlopen symbol not found in %s\n", dl_path);
        ptrace(PTRACE_DETACH, pid, 0, 0);
        return 1;
    }
    uint64_t dlopen_addr = dl_base + dlopen_off;

    struct user_regs_a64 saved, regs;
    errno = 0;
    if (get_regs(pid, &saved) != 0) { perror("GETREGSET"); ptrace(PTRACE_DETACH, pid, 0, 0); return 1; }
    fprintf(stderr, "regs ok pc=%#llx sp=%#llx\n", (unsigned long long)saved.pc, (unsigned long long)saved.sp);
    { char st[64]; snprintf(st, sizeof st, "/proc/%d/status", (int)pid); FILE* sf = fopen(st, "r"); if (sf) { char b[256]; while (fgets(b, sizeof b, sf)) if (!strncmp(b, "TracerPid:", 10)) fputs(b, stderr); fclose(sf); } }
    uint64_t st_start = 0, st_end = 0;
    char* st_map = map_path_for(pid, saved.sp, &st_start, &st_end);
    free(st_map);
    if (!st_start && !st_end) { st_start = saved.sp - 0x10000; st_end = saved.sp + 0x1000; }
    uint64_t slot = (saved.sp - 0x800) & ~7ULL;
    if (slot < st_start + 0x100 || slot + 512 > st_end) {
        fprintf(stderr, "no usable stack slot (sp=%#llx)\n", (unsigned long long)saved.sp);
        ptrace(PTRACE_DETACH, pid, 0, 0);
        return 1;
    }
    size_t so_len = strlen(so) + 1;
    errno = 0;
    if (write_bytes(pid, slot, so, so_len) != 0) { perror("write path"); ptrace(PTRACE_DETACH, pid, 0, 0); return 1; }
    fprintf(stderr, "wrote path at %#llx\n", (unsigned long long)slot);

    regs = saved;
    regs.x[0] = slot;
    regs.x[1] = 2;
    regs.sp = (slot - 0x200) & ~15ULL;
    regs.pc = dlopen_addr;
    regs.x[30] = 0;
    errno = 0;
    if (set_regs(pid, &regs) != 0) { perror("SETREGSET"); ptrace(PTRACE_DETACH, pid, 0, 0); return 1; }
    fprintf(stderr, "regs set pc=%#llx\n", (unsigned long long)dlopen_addr);

    if (ptrace(PTRACE_CONT, pid, 0, 0) == -1) { perror("PTRACE_CONT"); return 1; }
    if (waitpid(pid, &status, 0) == -1) { perror("waitpid2"); return 1; }
    uint64_t handle = 0;
    int stopped_sig = WIFSTOPPED(status) ? WSTOPSIG(status) : -1;
    struct user_regs_a64 after;
    if (get_regs(pid, &after) == 0) handle = after.x[0];

    if (!handle && dlerror_off) {
        struct user_regs_a64 r2 = saved;
        r2.x[0] = 0; r2.x[1] = 0;
        r2.sp = (slot - 0x200) & ~15ULL;
        r2.pc = dl_base + dlerror_off;
        r2.x[30] = 0;
        if (set_regs(pid, &r2) == 0 && ptrace(PTRACE_CONT, pid, 0, 0) == 0 &&
            waitpid(pid, &status, 0) != -1 && get_regs(pid, &after) == 0 && after.x[0]) {
            char msg[256] = {0};
            for (size_t i = 0; i + 8 <= sizeof(msg); i += 8) {
                uint64_t w = 0;
                if (peek(pid, after.x[0] + i, &w) != 0) break;
                memcpy(msg + i, &w, 8);
                if (memchr(&w, 0, 8)) break;
            }
            fprintf(stderr, "dlerror: %s\n", msg);
        }
    }

    set_regs(pid, &saved);
    if (stopped_sig == SIGSEGV || stopped_sig == SIGTRAP || stopped_sig == SIGILL) {
        ptrace(PTRACE_DETACH, pid, 0, 0);
    } else {
        ptrace(PTRACE_DETACH, pid, 0, (void*)(uintptr_t)(stopped_sig > 0 ? stopped_sig : 0));
    }
    fprintf(stderr, "dlopen=%#llx path=%s stopped_sig=%d handle=%#llx\n",
            (unsigned long long)dlopen_addr, so, stopped_sig, (unsigned long long)handle);
    return handle ? 0 : 1;
}
