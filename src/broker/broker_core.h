// The broker's decisions (DESIGN「ブローカー」), independent of the operating system.
//
// One Broker lives in one thread. The platform layer (platform_win.cpp) owns
// the pipes, the engine process and the clock; it calls the On* methods as
// things happen and OnTimer() when NextDeadline() has passed, and the Broker
// answers through the Platform interface. The tests drive it with a fake
// platform (tests/broker_core_test.cpp).
#pragma once

#include <cstdint>
#include <deque>
#include <map>
#include <set>
#include <string>
#include <vector>

namespace broker {

// DESIGN「定数」.
constexpr int ENGINE_MAX_EXITS = 3;  // this many exits in a row: stop
constexpr int64_t ENGINE_EXIT_WINDOW_MS = 600000;  // ready this long: the count starts again
constexpr int64_t ENGINE_HANG_MS = 5000;
constexpr int64_t ENGINE_START_MS = 600000;  // until ready; a first start builds the dictionary cache
constexpr int64_t NEVER = INT64_MAX;

using ClientId = uint64_t;

// Why the engine was given up, for the log and the management window (DESIGN「通知」).
enum class Stop { None, Exited, Hang };
const char* StopName(Stop stop);

enum class EngineState { Starting, Ready, Failed };

// What a platform event loop drives: the Broker, or the SelfTest.
class Handler {
public:
    virtual ~Handler() = default;
    virtual void OnClientConnected(ClientId, bool) {}
    virtual void OnClientLine(ClientId, const std::string&) {}
    virtual void OnClientClosed(ClientId) {}
    virtual void OnEngineLine(const std::string& line) = 0;
    virtual void OnEngineStderrLine(const std::string& line) = 0;
    virtual void OnEngineExit(int code) = 0;
    virtual void OnTimer() = 0;
    // The word registration window closed (or could not open).
    virtual void OnWordRegisterClosed() {}
    virtual int64_t NextDeadline() const = 0;
    virtual void Retry() {}
};

class Platform {
public:
    virtual ~Platform() = default;
    virtual int64_t Now() = 0;  // monotonic milliseconds
    // Start the engine; false when it could not even be started (the exit
    // is then reported by the Broker itself, not by the platform).
    virtual bool StartEngine(std::string& error) = 0;
    virtual void WriteEngine(const std::string& line) = 0;  // without '\n'
    // Forcibly end it; OnEngineExit follows once its output has been read.
    virtual void KillEngine() = 0;
    // Report a failed write via OnClientClosed after the current callback returns.
    virtual void WriteClient(ClientId client, const std::string& line) = 0;
    virtual void NotifyStopped(Stop reason) = 0;  // the one notice (DESIGN「通知」), once per stop
    virtual void ClearStopped() = 0;  // the stop the user was told about is over
    virtual void OpenAdmin(bool words) = 0;
    // Open the word registration window for this client; true when it is open
    // (the window may already be showing). The word is not written to the log.
    virtual bool OpenWordRegister(const std::string& word, const std::string& reading) {
        (void)word;
        (void)reading;
        return false;
    }
    virtual void Log(const std::string& line) = 0;
    virtual void Quit() = 0;
};

class Broker : public Handler {
public:
    explicit Broker(Platform& platform) : platform_(platform) {}

    void Start();
    // app_container: an app package's process (DESIGN「通信」); it is only let do what a TIP does.
    void OnClientConnected(ClientId client, bool app_container) override;
    void OnClientLine(ClientId client, const std::string& line) override;
    void OnClientClosed(ClientId client) override;
    void OnEngineLine(const std::string& line) override;
    void OnEngineStderrLine(const std::string& line) override;
    void OnEngineExit(int code) override;
    void OnTimer() override;
    int64_t NextDeadline() const override;
    void OnWordRegisterClosed() override;
    void Retry() override;  // the user asked: "もう一度試す", or a settings restart (DESIGN「メニュー」)

    EngineState State() const { return state_; }

private:
    struct Client {
        bool hello = false;
        bool app_container = false;
    };
    struct InFlight {
        ClientId client;
        long long seq;
        int64_t sent;
    };

    const char* ClientState() const;  // ready, starting, down
    void StartEngine();
    void EngineGone(int code);
    void SetState(EngineState state);
    void Broadcast(const std::string& line);
    void Kill(Stop reason);
    void Warn(const std::string& code);
    void UpdateKeymap(const std::string& json);
    void Log(const std::string& line) { platform_.Log(line); }

    Platform& platform_;
    EngineState state_ = EngineState::Starting;
    std::map<ClientId, Client> clients_;
    std::deque<InFlight> in_flight_;
    int exits_ = 0;  // in a row (DESIGN「見張り」)
    int64_t started_ = 0;  // when the current engine was started
    int64_t ready_at_ = 0;  // when it became ready
    bool restarting_ = false;  // killed on purpose to start again (Retry while running)
    bool killing_ = false;
    Stop kill_reason_ = Stop::None;
    std::string last_fatal_;  // the engine's last "fatal ..." stderr line
    std::vector<std::string> warnings_;  // of this engine, in the hello reply (the management window shows them)
    std::string keymap_;  // retained across engine restarts
    std::set<ClientId> word_register_requesters_;  // told when the registration window closes
};

}  // namespace broker
