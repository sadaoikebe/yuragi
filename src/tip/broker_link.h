// The TIP's connection to the broker (DESIGN「接続」).
#pragma once

#include <windows.h>

#include <atomic>
#include <deque>
#include <mutex>
#include <string>
#include <thread>

// One pipe and one reader thread per Tip. The thread waits for the pipe, the
// stop signal and the connect signal, and polls only while it waits for a pipe
// to appear (Open). Each line read is queued and the TIP's window is told;
// writes come from the UI thread.
class BrokerLink {
    friend struct TipFocusTest;
public:
    struct Item {
        enum Kind { Line, Connected, Lost, Unreachable, NotAllowed, Connecting } kind;
        std::string line;
    };

    BrokerLink() = default;
    ~BrokerLink();

    void Start(HWND notify, UINT message);
    void Stop();
    // Neither connected nor trying: only then does a connect signal start an attempt,
    // so no signal is left behind to start another one right after (DESIGN「接続」).
    bool Idle() const { return idle_; }
    void RequestConnect();
    bool Connected();
    HANDLE Arrived() const { return arrived_; }

    // From the UI thread, bounded: a write that does not finish in budget_ms
    // is cancelled and reported as failed (that key passes through).
    bool Write(const std::string& line, DWORD budget_ms);

    // Let the broker bring a window to the front: only the application in front can give
    // that right, and this runs inside it (the settings window is started by the broker).
    void AllowForeground();

    bool Pop(Item& item);

private:
    static bool WriteTo(HANDLE pipe, HANDLE done, const std::string& line, DWORD budget_ms);
    void Push(Item item);
    bool Stopping();
    void Run();
    void Close();
    // The pipe; when there is none, maybe start the broker (DESIGN「ブローカーを起動する条件」) and wait for
    // its pipe at most BROKER_WAIT_MS, looking every BROKER_POLL_MS.
    HANDLE Open(Item::Kind& why);
    void Read(HANDLE pipe);

    HWND notify_ = nullptr;
    UINT message_ = 0;
    std::wstring name_;
    HANDLE stop_ = nullptr, connect_ = nullptr, arrived_ = nullptr, write_done_ = nullptr;
    std::mutex pipe_lock_, queue_lock_;
    HANDLE pipe_ = INVALID_HANDLE_VALUE;
    std::deque<Item> queue_;
    std::atomic<bool> idle_{true};
    std::thread thread_;
};
