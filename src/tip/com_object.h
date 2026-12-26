// COM identity for the TIP's objects: reference counting and interface lookup.
#pragma once

#include <windows.h>

template <class Derived, class... Interfaces>
class ComObject : public Interfaces... {
public:
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** pp) override {
        if (!pp) return E_POINTER;
        *pp = nullptr;
        void* found = static_cast<Derived*>(this)->InterfaceFor(riid);
        if (!found) return E_NOINTERFACE;
        *pp = found;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return InterlockedIncrement(&refs_); }
    ULONG STDMETHODCALLTYPE Release() override {
        LONG n = InterlockedDecrement(&refs_);
        if (!n) delete static_cast<Derived*>(this);
        return n;
    }

protected:
    ~ComObject() = default;
    LONG refs_ = 1;
};
