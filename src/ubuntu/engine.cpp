#include "engine.h"

#include <glib-unix.h>
#include <glib.h>

#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

namespace yuragi {

namespace {
constexpr size_t PEER_LINE_MAX = 1 << 16;

fs::path Home() { return fs::path(g_get_home_dir()); }

fs::path ConfigPath() { return LocalDir() / "versions" / YURAGI_TAG / "engine.json"; }

void NonBlocking(int fd) { fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK); }

// Takes the whole lines out of `rest`, after appending what was read.
template <class Each> void Lines(std::string& rest, const char* data, size_t size, Each each) {
    rest.append(data, size);
    size_t start = 0;
    for (size_t end; (end = rest.find('\n', start)) != std::string::npos; start = end + 1)
        each(rest.substr(start, end - start));
    rest.erase(0, start);
}
}  // namespace

int64_t NowMs() { return g_get_monotonic_time() / 1000; }

fs::path LocalDir() { return Home() / ".local" / "share" / "yuragi-ime"; }

Engine& Engine::Get() {
    static Engine engine;
    return engine;
}

Engine::Engine()
    : broker_(std::make_unique<broker::Broker>(*this)),
      data_dir_(Home() / ".yuragi-ime"),
      log_(Home() / ".yuragi-ime" / "logs" / "input.log", Home() / ".yuragi-ime" / "logs" / "input.prev.log"),
      engine_log_(data_dir_ / "logs" / "engine.log", data_dir_ / "logs" / "engine.prev.log") {
    std::error_code ec;
    fs::create_directories(Home() / ".yuragi-ime" / "logs", ec);
    tables_[""] = tip_logic::DefaultKeyTable();
}

void Engine::Log(const std::string& line) { log_.Write(broker::Timestamp() + " input: " + line); }

const tip_logic::KeyTable& Engine::Table(const std::string& keyboard) const {
    auto found = tables_.find(keyboard);
    return found != tables_.end() ? found->second : tables_.at("");
}

void Engine::Start(Session& session) {
    session_ = &session;
    Listen();
    Call([&] {
        broker_->Start();
        broker_->OnClientConnected(SESSION, false);
        broker_->OnClientLine(SESSION, tip_logic::Hello());
    });
}

void Engine::Retry() { Call([&] { broker_->Retry(); }); }

void Engine::Stop() {
    if (input_ >= 0) close(input_);
    input_ = -1;
}

void Engine::Send(const std::string& line) { Call([&] { broker_->OnClientLine(SESSION, line); }); }

// Every call into the watcher: then its lines go out and its timer is set again.
template <class Body> void Engine::Call(Body body) {
    body();
    if (delivering_) return;  // the outer call delivers what this one added
    delivering_ = true;
    Deliver();
    delivering_ = false;
    Schedule();
}

// The watcher's lines, oldest first: the session's to it, the others to the settings window.
void Engine::Deliver() {
    while (!outbox_.empty()) {
        auto [client, line] = std::move(outbox_.front());
        outbox_.pop_front();
        if (client != SESSION) {
            auto peer = peers_.find(client);
            if (peer == peers_.end()) continue;
            line += '\n';
            if (send(peer->second.fd, line.data(), line.size(), MSG_NOSIGNAL | MSG_DONTWAIT) != (ssize_t)line.size()) {
                // It reads nothing, or it is gone.
                auto* id = new broker::ClientId(client);
                g_idle_add_full(G_PRIORITY_DEFAULT, [](gpointer data) -> gboolean {
                    Get().PeerClose(*static_cast<broker::ClientId*>(data));
                    return G_SOURCE_REMOVE;
                }, id, [](gpointer data) { delete static_cast<broker::ClientId*>(data); });
            }
            continue;
        }
        tip_logic::Message m;
        if (!tip_logic::ParseMessage(line, m)) continue;
        tip_json::Value v;
        tip_json::Parser(line).Parse(v);
        if (m.keymap) {
            tables_.clear();
            tables_[""] = *m.keymap;
            for (const auto& [name, json] : v.Get("keymap").Get("keyboards").object)
                if (auto table = tip_logic::ParseKeyTable(json)) tables_[name] = *table;
        }
        if (session_) session_->Receive(m);
    }
}

void Engine::Schedule() {
    if (timer_) g_source_remove(timer_);
    timer_ = 0;
    const int64_t at = broker_->NextDeadline();
    if (at == broker::NEVER) return;
    timer_ = g_timeout_add((guint)std::max<int64_t>(0, at - NowMs()) + 1, [](gpointer) -> gboolean {
        Engine& self = Get();
        self.timer_ = 0;
        self.Call([&] { self.broker_->OnTimer(); });
        return G_SOURCE_REMOVE;
    }, nullptr);
}

bool Engine::Wait(int64_t deadline, const std::function<bool()>& done) {
    while (true) {
        Deliver();
        if (done()) return true;
        const int64_t left = deadline - NowMs();
        if (left <= 0 || (output_ < 0 && errors_ < 0)) return done();
        pollfd fds[2] = {{output_, POLLIN, 0}, {errors_, POLLIN, 0}};
        const int ready = poll(fds, 2, (int)left);
        if (ready < 0 && errno != EINTR) return done();
        if (ready <= 0) continue;
        if (fds[0].revents) Read(output_, false);
        if (fds[1].revents) Read(errors_, true);
    }
}

// -- the engine process -----------------------------------------------------------------

bool Engine::StartEngine(std::string& error) {
    broker::EngineConfig config;
    if (!broker::ReadEngineConfig(ConfigPath(), config, error)) return false;
    config_ = config;
    // The user's data (yuragi.ime.config.DEFAULT_RUNTIME_DIR, or the engine's --data-dir).
    data_dir_ = Home() / ".yuragi-ime";
    for (size_t i = 0; i + 1 < config.args.size(); ++i)
        if (config.args[i] == "--data-dir") data_dir_ = fs::u8path(config.args[i + 1]);
    std::error_code ec;
    fs::create_directories(data_dir_ / "logs", ec);
    engine_log_ = broker::BoundedLog(data_dir_ / "logs" / "engine.log", data_dir_ / "logs" / "engine.prev.log");
    engine_log_.Rotate();

    std::vector<char*> argv;
    argv.push_back(config.python.data());
    for (auto& arg : config.args) argv.push_back(arg.data());
    argv.push_back(nullptr);
    // DESIGN「エンジンの起動のしかた」: the user's environment does not reach the bundled runtime.
    gchar** env = g_get_environ();
    for (const char* name : {"PYTHONPATH", "PYTHONHOME"}) env = g_environ_unsetenv(env, name);
    for (auto [name, value] : {std::pair{"PYTHONUTF8", "1"}, {"PYTHONIOENCODING", "utf-8"},
                               {"PYTHONNOUSERSITE", "1"}, {"HF_HUB_OFFLINE", "1"}})
        env = g_environ_setenv(env, name, value, TRUE);
    GError* failure = nullptr;
    GPid pid = 0;
    const bool started = g_spawn_async_with_pipes(
        config.app.c_str(), argv.data(), env, G_SPAWN_DO_NOT_REAP_CHILD, nullptr, nullptr, &pid,
        &input_, &output_, &errors_, &failure);
    g_strfreev(env);
    if (!started) {
        error = failure->message;
        g_error_free(failure);
        return false;
    }
    pid_ = pid;
    exited_ = false;
    output_rest_.clear();
    errors_rest_.clear();
    // A full pipe (an engine that reads nothing) must not stop the application's key.
    NonBlocking(input_);
    NonBlocking(output_);
    NonBlocking(errors_);
    auto watch = [](int fd, bool errors) {
        return g_unix_fd_add(fd, (GIOCondition)(G_IO_IN | G_IO_HUP | G_IO_ERR), [](gint fd, GIOCondition, gpointer data) -> gboolean {
            Get().Read(fd, data != nullptr);
            return G_SOURCE_CONTINUE;  // Read() removes it at the end
        }, errors ? (gpointer)1 : nullptr);
    };
    output_watch_ = watch(output_, false);
    errors_watch_ = watch(errors_, true);
    child_watch_ = g_child_watch_add(pid, [](GPid pid, gint status, gpointer) {
        Engine& self = Get();
        g_spawn_close_pid(pid);
        self.child_watch_ = 0;
        self.exited_ = true;
        self.exit_code_ = WIFEXITED(status) ? WEXITSTATUS(status) : -WTERMSIG(status);
        self.Ended();
    }, nullptr);
    Log("engine started pid " + std::to_string(pid_));
    return true;
}

void Engine::Read(int fd, bool errors) {
    char buffer[1 << 16];
    const ssize_t count = read(fd, buffer, sizeof buffer);
    if (count < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (count > 0) {
        if (errors) {
            Lines(errors_rest_, buffer, (size_t)count, [&](const std::string& line) {
                engine_log_.Write(line);
                Call([&] { broker_->OnEngineStderrLine(line); });
            });
        } else {
            Lines(output_rest_, buffer, (size_t)count, [&](const std::string& line) {
                Call([&] { broker_->OnEngineLine(line); });
            });
        }
        return;
    }
    // The end of the stream.
    g_source_remove(errors ? errors_watch_ : output_watch_);
    (errors ? errors_watch_ : output_watch_) = 0;
    close(fd);
    (errors ? errors_ : output_) = -1;
    if (!errors && !exited_) {
        // Its stdout is closed: one that does not end by itself is ended.
        g_timeout_add(2000, [](gpointer data) -> gboolean {
            Engine& self = Get();
            if (self.pid_ == GPOINTER_TO_INT(data) && !self.exited_) kill(self.pid_, SIGKILL);
            return G_SOURCE_REMOVE;
        }, GINT_TO_POINTER(pid_));
    }
    Ended();
}

// The exit is told once the process and both of its streams have ended.
void Engine::Ended() {
    if (!exited_ || output_ >= 0 || errors_ >= 0) return;
    if (input_ >= 0) close(input_);
    input_ = -1;
    pid_ = -1;
    exited_ = false;
    const int code = exit_code_;
    Call([&] { broker_->OnEngineExit(code); });
}

void Engine::WriteEngine(const std::string& line) {
    if (input_ < 0) return;
    const std::string data = line + '\n';
    const ssize_t written = write(input_, data.data(), data.size());
    if (written == (ssize_t)data.size()) return;
    // Nothing went out: the watcher ends an engine that does not answer (ENGINE_HANG_MS).
    Log("engine write failed (" + std::to_string(written) + " of " + std::to_string(data.size()) + ")");
    if (written > 0) KillEngine();  // half a line went out: the stream cannot be used again
}

void Engine::KillEngine() {
    if (pid_ > 0 && !exited_) kill(pid_, SIGKILL);
}

void Engine::WriteClient(broker::ClientId client, const std::string& line) { outbox_.emplace_back(client, line); }

// DESIGN「通知」: logs/notices.log is where the settings window reads the last stop from.
void Engine::NotifyStopped(broker::Stop reason) {
    Log(std::string("conversion stopped: ") + broker::StopName(reason));
    broker::RecordStop(data_dir_ / "logs", reason);
}

// docs/UBUNTU.md §5: the window is engine.json's "settings", given engine.json.
void Engine::OpenSettings(const char* pane) {
    broker::EngineConfig config;
    std::string error;
    if (!broker::ReadEngineConfig(ConfigPath(), config, error) || config.settings.empty()) {
        Log("settings window not opened: " + (error.empty() ? "engine.json names no settings" : error));
        return;
    }
    std::string path = ConfigPath().u8string();
    std::vector<char*> argv{const_cast<char*>("/usr/bin/python3"), config.settings.data(), path.data()};
    std::string flag = "--pane", name = pane ? pane : "";
    if (pane) {
        argv.push_back(flag.data());
        argv.push_back(name.data());
    }
    argv.push_back(nullptr);
    GError* failure = nullptr;
    if (!g_spawn_async(config.app.c_str(), argv.data(), nullptr, G_SPAWN_DEFAULT, nullptr, nullptr, nullptr, &failure)) {
        Log(std::string("settings window not opened: ") + failure->message);
        g_error_free(failure);
    }
}

// -- the settings window's socket -------------------------------------------------------

void Engine::Listen() {
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    const std::string path = (LocalDir() / "broker.sock").u8string();
    if (path.size() >= sizeof address.sun_path) {
        Log("the socket path is too long");
        return;
    }
    std::error_code ec;
    fs::create_directories(LocalDir(), ec);
    path.copy(address.sun_path, path.size());
    const int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return;
    unlink(path.c_str());  // a socket left by a process that ended
    const mode_t old = umask(0177);
    const bool bound = bind(fd, (sockaddr*)&address, sizeof address) == 0;
    umask(old);
    if (!bound || listen(fd, 4) != 0) {
        Log("no socket for the settings window (errno " + std::to_string(errno) + ")");
        close(fd);
        return;
    }
    listener_ = fd;
    g_unix_fd_add(fd, G_IO_IN, [](gint, GIOCondition, gpointer) -> gboolean {
        Get().Accept();
        return G_SOURCE_CONTINUE;
    }, nullptr);
}

void Engine::Accept() {
    const int fd = accept4(listener_, nullptr, nullptr, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (fd < 0) return;
    const broker::ClientId id = ++last_peer_;
    const unsigned watch = g_unix_fd_add(fd, (GIOCondition)(G_IO_IN | G_IO_HUP | G_IO_ERR),
                                         [](gint, GIOCondition, gpointer data) -> gboolean {
        Get().PeerRead((broker::ClientId)GPOINTER_TO_SIZE(data));
        return G_SOURCE_CONTINUE;  // PeerClose() removes it
    }, GSIZE_TO_POINTER(id));
    peers_[id] = Peer{fd, watch, ""};
    Call([&] { broker_->OnClientConnected(id, false); });
}

void Engine::PeerRead(broker::ClientId id) {
    auto peer = peers_.find(id);
    if (peer == peers_.end()) return;
    char buffer[4096];
    const ssize_t count = recv(peer->second.fd, buffer, sizeof buffer, 0);
    if (count < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (count <= 0 || peer->second.rest.size() + (size_t)count > PEER_LINE_MAX) {
        PeerClose(id);
        return;
    }
    std::vector<std::string> lines;
    Lines(peer->second.rest, buffer, (size_t)count, [&](const std::string& line) { lines.push_back(line); });
    for (const auto& line : lines) Call([&] { broker_->OnClientLine(id, line); });
}

void Engine::PeerClose(broker::ClientId id) {
    auto peer = peers_.find(id);
    if (peer == peers_.end()) return;
    g_source_remove(peer->second.watch);
    close(peer->second.fd);
    peers_.erase(peer);
    Call([&] { broker_->OnClientClosed(id); });
}

}  // namespace yuragi
