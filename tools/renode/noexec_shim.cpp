// Compatibility only: read-only rootfs, noexec tmpfs and confine.py seccomp
// are the security boundary, not this loader.
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <cstring>
#include <initializer_list>

#ifndef TRACE_RENODE_TLIB_PATH
#define TRACE_RENODE_TLIB_PATH "/opt/renode/tlib/Antmicro.Renode.translate-arm-m-le.so"
#endif

namespace {
using Dlopen = void* (*)(const char*, int);
using Dlsym = void* (*)(void*, const char*);

void* resolve(const char* name) {
    for (const char* version : {"GLIBC_2.34", "GLIBC_2.17", "GLIBC_2.2.5"}) {
        if (void* result = dlvsym(RTLD_NEXT, name, version)) return result;
    }
    return nullptr;
}

bool identical(const char* path) {
    int a = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    int b = open(TRACE_RENODE_TLIB_PATH, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    struct stat sa{}, sb{};
    bool equal = a >= 0 && b >= 0 && fstat(a, &sa) == 0 && fstat(b, &sb) == 0 &&
        S_ISREG(sa.st_mode) && S_ISREG(sb.st_mode) && sa.st_size > 0 && sa.st_size == sb.st_size;
    char left[8192], right[8192];
    while (equal) {
        ssize_t n = read(a, left, sizeof(left));
        ssize_t m = read(b, right, sizeof(right));
        if (n < 0 || m != n || (n > 0 && memcmp(left, right, n) != 0)) {
            equal = false;
            break;
        }
        if (n == 0) break;
    }
    if (a >= 0) close(a);
    if (b >= 0) close(b);
    return equal;
}

void* runtime_dlopen(const char* filename, int flags) {
    auto real = reinterpret_cast<Dlopen>(resolve("dlopen"));
    if (!real) return nullptr;
    if (!filename) return real(nullptr, flags);
    if (strncmp(filename, "/tmp/", 5) == 0 || strncmp(filename, "/var/tmp/", 9) == 0 ||
        strstr(filename, "Antmicro.Renode.translate-")) {
        const char* base = strrchr(filename, '/');
        base = base ? base + 1 : filename;
        if (strcmp(base, "0-Antmicro.Renode.translate-arm-m-le.so") != 0 || !identical(filename))
            return nullptr;
        return real(TRACE_RENODE_TLIB_PATH, flags);
    }
    return real(filename, flags);
}
}

extern "C" void* dlsym(void* handle, const char* symbol) {
    if (symbol && strcmp(symbol, "dlopen") == 0) return reinterpret_cast<void*>(&runtime_dlopen);
    auto real = reinterpret_cast<Dlsym>(resolve("dlsym"));
    return real ? real(handle, symbol) : nullptr;
}
