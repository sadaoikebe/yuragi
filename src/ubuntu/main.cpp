// The Yuragi input program for IBus (docs/UBUNTU.md §3). IBus starts it when one of its input
// sources is selected: it says who it is first, then starts the engine.
#include <ibus.h>

#include <unistd.h>

#include <csignal>
#include <string>

#include "engine.h"
#include "input.h"

namespace {

using yuragi::Input;

// The IBus engine of each input source: both hand everything to the one Input.
struct YuragiEngine {
    IBusEngine parent;
};
struct YuragiEngineClass {
    IBusEngineClass parent;
};

G_DEFINE_TYPE(YuragiEngine, yuragi_engine, IBUS_TYPE_ENGINE)

void yuragi_engine_init(YuragiEngine*) {}

gboolean ProcessKey(IBusEngine* engine, guint keyval, guint keycode, guint state) {
    return Input::Get().ProcessKey(engine, keyval, keycode, state);
}
void Enable(IBusEngine* engine) { Input::Get().Enable(engine); }
void FocusIn(IBusEngine* engine) { Input::Get().FocusIn(engine); }
void EndInput(IBusEngine*) { Input::Get().EndInput(); }
void PropertyActivate(IBusEngine*, const gchar* name, guint) { Input::Get().Activate(name ? name : ""); }
void ContentType(IBusEngine*, guint purpose, guint) { Input::Get().ContentType(purpose); }
void Destroy(IBusObject* object) {
    Input::Get().Destroyed(IBUS_ENGINE(object));
    IBUS_OBJECT_CLASS(yuragi_engine_parent_class)->destroy(object);
}

void yuragi_engine_class_init(YuragiEngineClass* klass) {
    IBusEngineClass* engine = IBUS_ENGINE_CLASS(klass);
    engine->process_key_event = ProcessKey;
    engine->enable = Enable;
    engine->focus_in = FocusIn;
    engine->focus_out = EndInput;
    engine->reset = EndInput;
    engine->disable = EndInput;
    engine->property_activate = PropertyActivate;
    engine->set_content_type = ContentType;
    IBUS_OBJECT_CLASS(klass)->destroy = Destroy;
}

}  // namespace

int main() {
    signal(SIGPIPE, SIG_IGN);  // an engine or a settings window that is gone must not end this process
    ibus_init();
    IBusBus* bus = ibus_bus_new();
    if (!ibus_bus_is_connected(bus)) {
        yuragi::Engine::Get().Log("no connection to IBus");
        return 1;
    }
    // IBus asks the program to end by closing the connection: the engine ends with it.
    g_signal_connect(bus, "disconnected", G_CALLBACK(+[](IBusBus*, gpointer) {
        yuragi::Engine::Get().Stop();
        ibus_quit();
    }), nullptr);
    IBusFactory* factory = ibus_factory_new(ibus_bus_get_connection(bus));
    ibus_factory_add_engine(factory, "yuragi-jis", yuragi_engine_get_type());
    ibus_factory_add_engine(factory, "yuragi-us", yuragi_engine_get_type());
    ibus_bus_request_name(bus, "io.github.yuragi.IBus", 0);
    yuragi::Engine::Get().Log(std::string("start pid ") + std::to_string(getpid()));
    yuragi::Engine::Get().Start(Input::Get());
    ibus_main();
    return 0;
}
