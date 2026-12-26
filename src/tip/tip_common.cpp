// Shared pieces of the TIP: logging, the DLL path and module globals.
#include "tip_common.h"

#include <cstdarg>
#include <cstdio>
#include <cwchar>

// {A7C4E201-0B3A-4F11-9E61-0C1A0B7E0A01}
const CLSID CLSID_YuragiTip = {
    0xa7c4e201, 0x0b3a, 0x4f11, {0x9e, 0x61, 0x0c, 0x1a, 0x0b, 0x7e, 0x0a, 0x01}};
// {A7C4E202-0B3A-4F11-9E61-0C1A0B7E0A01}
const GUID GUID_YuragiProfile = {
    0xa7c4e202, 0x0b3a, 0x4f11, {0x9e, 0x61, 0x0c, 0x1a, 0x0b, 0x7e, 0x0a, 0x01}};
// {A7C4E206-0B3A-4F11-9E61-0C1A0B7E0A01}
const GUID GUID_YuragiToggle = {
    0xa7c4e206, 0x0b3a, 0x4f11, {0x9e, 0x61, 0x0c, 0x1a, 0x0b, 0x7e, 0x0a, 0x01}};

LONG g_locks = 0;
HINSTANCE g_hinst = nullptr;
bool g_log = false;

void Log(const wchar_t* fmt, ...) {
    if (!g_log) return;
    wchar_t path[MAX_PATH];
    GetTempPathW(MAX_PATH, path);
    wcscat_s(path, L"yuragi_tip.log");
    FILE* f = nullptr;
    _wfopen_s(&f, path, L"ab");
    if (!f) return;
    wchar_t buf[1024];
    va_list ap;
    va_start(ap, fmt);
    _vsnwprintf_s(buf, _TRUNCATE, fmt, ap);  // vswprintf_s ends the host application on overflow
    va_end(ap);
    char line[sizeof(buf) / sizeof(buf[0]) * 3 + 1];  // UTF-8, one line per call
    int n = WideCharToMultiByte(CP_UTF8, 0, buf, -1, line, (int)sizeof(line) - 1, nullptr, nullptr);
    if (n > 0) {
        line[n - 1] = '\n';
        fwrite(line, 1, (size_t)n, f);
    }
    fclose(f);
}

std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0);
    if (n <= 0) return {};
    std::wstring w(n, 0);
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), w.data(), n);
    return w;
}

std::filesystem::path DllPath() {
    wchar_t path[MAX_PATH];
    GetModuleFileNameW(g_hinst, path, MAX_PATH);
    return std::filesystem::path(path);
}
