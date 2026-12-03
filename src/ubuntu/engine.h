// The conversion engine as a child process, its watcher (broker_core), the settings window's
// socket and the logs (docs/UBUNTU.md §3.6). All on the one thread of the IBus loop.
#pragma once

#include <cstdint>
#include <deque>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "../broker/broker_core.h"
#include "../broker/support.h"
#include "tip_logic.h"

namespace yuragi {

namespace fs = std::filesystem;

int64_t NowMs();  // the clock of every `t`, and of the engine's deadlines

// The input program's one session: the engine's lines for it (DESIGN「通信」).
class Session {
public:
    virtual ~Session() = default;
    virtual void Receive(const tip_logic::Message& m) = 0;
};

class Engine : public broker::Platform {
public:
    static Engine& Get();

    void Start(Session& session);  // the session says hello; the engine is started
    void Stop();  // the engine's stdin is closed: it ends by itself (DESIGN §5)
    void Retry() { Call([&] { broker_->Retry(); }); }
    broker::EngineState State() const { return broker_->State(); }

    // The eat table for the keyboard a key was typed on (DESIGN「通信」 keyboard).
    const tip_logic::KeyTable& Table(const std::string& keyboard) const;

    long long NextSeq() { return ++last_seq_; }
    // A request with a seq: the session gets one line with that seq, from the engine or the watcher.
    void Send(const std::string& line);
    // Reads the engine until done() or the deadline (NowMs), handing its lines over as they come.
    bool Wait(int64_t deadline, const std::function<bool()>& done);

    void OpenSettings(const char* pane);
    void Log(const std::string& line) override;

    // -- broker::Platform -------------------------------------------------------------------
    int64_t Now() override { return NowMs(); }
    bool StartEngine(std::string& error) override;
    void WriteEngine(const std::string& line) override;
    void KillEngine() override;
    void WriteClient(broker::ClientId client, const std::string& line) override;
    void NotifyStopped(broker::Stop reason) override;
    void ClearStopped() override {}
    void OpenAdmin() override { OpenSettings(nullptr); }
    void Quit() override {}

private:
    Engine();
    template <class Body> void Call(Body body);
    void Deliver();
    void Schedule();
    void Read(int fd, bool errors);
    void Ended();
    void Listen();
    void Accept();
    void PeerRead(broker::ClientId id);
    void PeerClose(broker::ClientId id);

    std::unique_ptr<broker::Broker> broker_;
    Session* session_ = nullptr;
    std::optional<broker::EngineConfig> config_;
    fs::path data_dir_;
    broker::BoundedLog log_, engine_log_;
    std::map<std::string, tip_logic::KeyTable> tables_;  // "" is the one for every keyboard
    long long last_seq_ = 0;
    std::deque<std::pair<broker::ClientId, std::string>> outbox_;
    bool delivering_ = false;
    unsigned timer_ = 0;
    // The engine process.
    int pid_ = -1;
    int input_ = -1, output_ = -1, errors_ = -1;
    unsigned output_watch_ = 0, errors_watch_ = 0, child_watch_ = 0;
    std::string output_rest_, errors_rest_;
    bool exited_ = false;
    int exit_code_ = 0;
    // The settings window's socket (DESIGN「通信」; yuragi/ime/broker_client.py).
    struct Peer {
        int fd;
        unsigned watch;
        std::string rest;
    };
    int listener_ = -1;
    std::map<broker::ClientId, Peer> peers_;
    broker::ClientId last_peer_ = 1;  // 1 is the session
};

constexpr broker::ClientId SESSION = 1;

fs::path LocalDir();  // ~/.local/share/yuragi-ime (docs/UBUNTU.md §6)

}  // namespace yuragi
