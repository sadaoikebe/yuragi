// The TIP's connection to the broker, whether this process may start the broker, and the pipe check.
#include "broker_link.h"

#include <sddl.h>
#include <userenv.h>

#include <filesystem>
#include <vector>

#include "tip_common.h"
#include "tip_logic.h"
#include "tip_peer.h"

#ifndef YURAGI_TAG
#define YURAGI_TAG "dev"
#endif

namespace fs = std::filesystem;

static const wchar_t kProductKey[] = L"Software\\yuragi-ime";

static std::wstring PipeName() {
    std::wstring name = L"\\\\.\\pipe\\yuragi-ime-";
    HANDLE token = nullptr;
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) {
        DWORD size = 0;
        GetTokenInformation(token, TokenUser, nullptr, 0, &size);
        std::vector<BYTE> buffer(size);
        if (GetTokenInformation(token, TokenUser, buffer.data(), size, &size)) {
            LPWSTR sid = nullptr;
            if (ConvertSidToStringSidW(reinterpret_cast<TOKEN_USER*>(buffer.data())->User.Sid, &sid)) {
                name += sid;
                LocalFree(sid);
            }
        }
        CloseHandle(token);
    }
    DWORD session = 0;
    ProcessIdToSessionId(GetCurrentProcessId(), &session);
    return name + L"-" + std::to_wstring(session);
}

static bool TagMatches() {
    wchar_t value[128];
    DWORD size = sizeof value;
    if (RegGetValueW(HKEY_CURRENT_USER, kProductKey, L"Tag", RRF_RT_REG_SZ, nullptr, value, &size) !=
        ERROR_SUCCESS)
        return false;
    return Utf8ToWide(YURAGI_TAG) == value;
}

// Medium integrity exactly, and not an app container: neither sandboxed (it
// could not read the dictionary) nor elevated (the broker must not run as admin).
static bool MediumIntegrity() {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return false;
    bool medium = false;
    DWORD container = 0, size = sizeof container;
    bool app_container = GetTokenInformation(token, TokenIsAppContainer, &container, size, &size) &&
                         container;
    size = 0;
    GetTokenInformation(token, TokenIntegrityLevel, nullptr, 0, &size);
    std::vector<BYTE> buffer(size);
    if (!app_container &&
        GetTokenInformation(token, TokenIntegrityLevel, buffer.data(), size, &size)) {
        auto label = reinterpret_cast<TOKEN_MANDATORY_LABEL*>(buffer.data());
        DWORD rid = *GetSidSubAuthority(label->Label.Sid,
                                        *GetSidSubAuthorityCount(label->Label.Sid) - 1);
        medium = rid >= SECURITY_MANDATORY_MEDIUM_RID && rid < SECURITY_MANDATORY_HIGH_RID;
    }
    CloseHandle(token);
    return medium;
}

// Whether this process may start the broker (DESIGN「ブローカーを起動する条件」).
// Every condition must hold. The broker's own single-instance lock and
// CONNECT_MIN_INTERVAL_MS bound how often it is started; there is no count.
static bool MaySpawn() { return TagMatches() && MediumIntegrity(); }

// The broker beside this DLL (Program Files: nobody else can replace it),
// away from the application's job, with no handles and the user's default
// environment. A failure is not retried here (DESIGN「ブローカーを起動する条件」).
static bool SpawnBroker() {
    const fs::path dir = DllPath().parent_path();
    const fs::path exe = dir / L"yuragi-broker.exe";
    std::wstring command = L"\"" + exe.wstring() + L"\"";
    LPVOID environment = nullptr;
    HANDLE token = nullptr;
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY | TOKEN_DUPLICATE, &token)) {
        CreateEnvironmentBlock(&environment, token, FALSE);
        CloseHandle(token);
    }
    STARTUPINFOW si = {};
    si.cb = sizeof si;
    PROCESS_INFORMATION pi = {};
    BOOL made = CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, FALSE,
                               CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB |
                                   CREATE_UNICODE_ENVIRONMENT,
                               environment, dir.c_str(), &si, &pi);
    DWORD error = made ? 0 : GetLastError();
    if (environment) DestroyEnvironmentBlock(environment);
    if (!made) {
        Log(L"broker not started (error %lu)", error);
        return false;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    Log(L"broker started");
    return true;
}

static bool SamePath(const fs::path& a, const fs::path& b) {
    const std::wstring x = a.wstring(), y = b.wstring();
    return CompareStringOrdinal(x.c_str(), (int)x.size(), y.c_str(), (int)y.size(), TRUE) == CSTR_EQUAL;
}

// DESIGN「通信」: the pipe's server is a broker of this installation, not whoever made a
// pipe of that name while there was no broker. Its executable is yuragi-broker.exe beside
// this DLL, or in another version's folder beside this one's (an application that stays
// open across an update keeps the old DLL, DESIGN「インストールと更新」).
// An application in an AppContainer (UWP, the Start menu's search box) may not open the
// broker's process: there, the pipe's maker is checked instead (tip_peer::MadeByThisUser).
static bool ServedByBroker(HANDLE pipe) {
    ULONG pid = 0;
    if (!GetNamedPipeServerProcessId(pipe, &pid)) return false;
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return GetLastError() == ERROR_ACCESS_DENIED && tip_peer::MadeByThisUser(pipe);
    wchar_t path[MAX_PATH];
    DWORD size = MAX_PATH;
    bool named = QueryFullProcessImageNameW(process, 0, path, &size);
    CloseHandle(process);
    if (!named) return false;
    const fs::path exe(std::wstring(path, size)), dir = exe.parent_path();
    const fs::path mine = DllPath().parent_path();
    return SamePath(exe, dir / L"yuragi-broker.exe") &&
           (SamePath(dir, mine) || SamePath(dir.parent_path(), mine.parent_path()));
}

BrokerLink::~BrokerLink() { Stop(); }

void BrokerLink::Start(HWND notify, UINT message) {
    notify_ = notify;
    message_ = message;
    name_ = PipeName();
    // Started again after Stop (the TIP deactivated and activated again): the attempt
    // or connection that was stopped is gone.
    idle_ = true;
    queue_.clear();
    stop_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    connect_ = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    arrived_ = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    write_done_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    thread_ = std::thread([this] { Run(); });
}

void BrokerLink::Stop() {
    if (!thread_.joinable()) return;
    SetEvent(stop_);
    thread_.join();
    for (HANDLE h : {stop_, connect_, arrived_, write_done_}) CloseHandle(h);
    stop_ = connect_ = arrived_ = write_done_ = nullptr;
}

void BrokerLink::RequestConnect() {
    idle_ = false;
    SetEvent(connect_);
}

bool BrokerLink::Connected() {
    std::lock_guard<std::mutex> lock(pipe_lock_);
    return pipe_ != INVALID_HANDLE_VALUE;
}

// From the UI thread, bounded: a write that does not finish in budget_ms
// is cancelled and reported as failed (that key passes through).
bool BrokerLink::Write(const std::string& line, DWORD budget_ms) {
    std::lock_guard<std::mutex> lock(pipe_lock_);
    if (pipe_ == INVALID_HANDLE_VALUE) return false;
    return WriteTo(pipe_, write_done_, line, budget_ms);
}

void BrokerLink::AllowForeground() {
    std::lock_guard<std::mutex> lock(pipe_lock_);
    ULONG pid = 0;
    if (pipe_ != INVALID_HANDLE_VALUE && GetNamedPipeServerProcessId(pipe_, &pid))
        AllowSetForegroundWindow(pid);
}

bool BrokerLink::Pop(Item& item) {
    std::lock_guard<std::mutex> lock(queue_lock_);
    if (queue_.empty()) return false;
    item = std::move(queue_.front());
    queue_.pop_front();
    return true;
}

bool BrokerLink::WriteTo(HANDLE pipe, HANDLE done, const std::string& line, DWORD budget_ms) {
    std::string data = line + "\n";
    OVERLAPPED ov = {};
    ResetEvent(done);
    ov.hEvent = done;
    DWORD written = 0;
    if (!WriteFile(pipe, data.data(), (DWORD)data.size(), nullptr, &ov)) {
        if (GetLastError() != ERROR_IO_PENDING) return false;
        if (WaitForSingleObject(done, budget_ms) != WAIT_OBJECT_0) {
            CancelIoEx(pipe, &ov);
            GetOverlappedResult(pipe, &ov, &written, TRUE);
            return false;
        }
    }
    return GetOverlappedResult(pipe, &ov, &written, FALSE) && written == data.size();
}

void BrokerLink::Push(Item item) {
    {
        std::lock_guard<std::mutex> lock(queue_lock_);
        queue_.push_back(std::move(item));
    }
    SetEvent(arrived_);
    PostMessageW(notify_, message_, 0, 0);
}

bool BrokerLink::Stopping() { return WaitForSingleObject(stop_, 0) == WAIT_OBJECT_0; }

void BrokerLink::Run() {
    for (;;) {
        HANDLE waits[] = {stop_, connect_};
        if (WaitForMultipleObjects(2, waits, FALSE, INFINITE) != WAIT_OBJECT_0 + 1) return;
        Item::Kind why = Item::Unreachable;
        HANDLE pipe = Open(why);
        if (pipe == INVALID_HANDLE_VALUE) {
            if (Stopping()) return;
            idle_ = true;
            Push({why, {}});
            continue;
        }
        // The hello goes first; only then may the UI thread write (keys).
        HANDLE hello_done = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        bool greeted = WriteTo(pipe, hello_done, tip_logic::Hello(),
                               tip_logic::KEY_BUDGET_MS);
        CloseHandle(hello_done);
        if (!greeted) {
            CloseHandle(pipe);
            idle_ = true;
            Push({Item::Unreachable, {}});
            continue;
        }
        {
            std::lock_guard<std::mutex> lock(pipe_lock_);
            pipe_ = pipe;
        }
        Push({Item::Connected, {}});
        Read(pipe);
        Close();
        if (Stopping()) return;
        idle_ = true;
        Push({Item::Lost, {}});
    }
}

void BrokerLink::Close() {
    std::lock_guard<std::mutex> lock(pipe_lock_);
    if (pipe_ != INVALID_HANDLE_VALUE) CloseHandle(pipe_);
    pipe_ = INVALID_HANDLE_VALUE;
}

HANDLE BrokerLink::Open(Item::Kind& why) {
    bool spawned = false;
    ULONGLONG deadline = 0;
    for (;;) {
        // The server may only identify this client, never act as it. Writing is
        // FILE_WRITE_DATA, all an app package is given (DESIGN「通信」).
        HANDLE pipe = CreateFileW(name_.c_str(), GENERIC_READ | FILE_WRITE_DATA, 0, nullptr,
                                  OPEN_EXISTING,
                                  FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION,
                                  nullptr);
        if (pipe != INVALID_HANDLE_VALUE) {
            if (ServedByBroker(pipe)) return pipe;
            CloseHandle(pipe);
            Log(L"pipe refused: its server is not the broker");
            why = Item::NotAllowed;
            return INVALID_HANDLE_VALUE;
        }
        DWORD error = GetLastError();
        if (error == ERROR_ACCESS_DENIED) {
            why = Item::NotAllowed;  // e.g. a sandbox the pipe does not admit (DESIGN「通信」)
            return INVALID_HANDLE_VALUE;
        }
        if (error != ERROR_FILE_NOT_FOUND && error != ERROR_PIPE_BUSY) {
            why = Item::Unreachable;
            return INVALID_HANDLE_VALUE;
        }
        if (error == ERROR_FILE_NOT_FOUND && !spawned) {
            if (!MaySpawn()) {
                why = Item::NotAllowed;
                return INVALID_HANDLE_VALUE;
            }
            if (!SpawnBroker()) {
                why = Item::Unreachable;
                return INVALID_HANDLE_VALUE;
            }
            spawned = true;
            deadline = GetTickCount64() + tip_logic::BROKER_WAIT_MS;
            Push({Item::Connecting, {}});
        }
        if (!spawned) deadline = deadline ? deadline : GetTickCount64() + tip_logic::BROKER_WAIT_MS;
        if (GetTickCount64() >= deadline) {
            why = Item::Unreachable;
            return INVALID_HANDLE_VALUE;
        }
        if (WaitForSingleObject(stop_, tip_logic::BROKER_POLL_MS) == WAIT_OBJECT_0)
            return INVALID_HANDLE_VALUE;
    }
}

void BrokerLink::Read(HANDLE pipe) {
    HANDLE done = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    std::string buffer;
    char chunk[16384];
    for (;;) {
        OVERLAPPED ov = {};
        ov.hEvent = done;
        ResetEvent(done);
        DWORD n = 0;
        if (!ReadFile(pipe, chunk, sizeof chunk, nullptr, &ov) && GetLastError() != ERROR_IO_PENDING)
            break;
        HANDLE waits[] = {stop_, done};
        if (WaitForMultipleObjects(2, waits, FALSE, INFINITE) == WAIT_OBJECT_0) {
            CancelIoEx(pipe, &ov);
            GetOverlappedResult(pipe, &ov, &n, TRUE);
            break;
        }
        if (!GetOverlappedResult(pipe, &ov, &n, FALSE) || n == 0) break;
        buffer.append(chunk, n);
        size_t start = 0;
        for (size_t nl; (nl = buffer.find('\n', start)) != std::string::npos; start = nl + 1)
            Push({Item::Line, buffer.substr(start, nl - start)});
        buffer.erase(0, start);
    }
    CloseHandle(done);
}
