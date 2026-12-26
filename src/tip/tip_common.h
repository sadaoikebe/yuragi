// Shared pieces of the TIP: logging, the DLL path, module globals and creating the Tip.
#pragma once

#include <windows.h>

#include <filesystem>
#include <string>

extern LONG g_locks;
extern HINSTANCE g_hinst;
extern bool g_log;  // tip.json "log": true
extern const CLSID CLSID_YuragiTip;
extern const GUID GUID_YuragiProfile;
extern const GUID GUID_YuragiToggle;

// Only when tip.json asks for it: every application writes here.
void Log(const wchar_t* fmt, ...);
std::wstring Utf8ToWide(const std::string& s);
std::filesystem::path DllPath();
HRESULT CreateTip(REFIID riid, void** pp);
