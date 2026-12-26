// COM registration and the DLL's entry points (run elevated by packaging/elevated.ps1).
#include <windows.h>
#include <msctf.h>

#include <cwchar>
#include <string>
#include <wrl/client.h>

#include "com_object.h"
#include "resource.h"
#include "tip_common.h"

using Microsoft::WRL::ComPtr;

static const GUID kCats[] = {
    GUID_TFCAT_TIP_KEYBOARD,
    GUID_TFCAT_DISPLAYATTRIBUTEPROVIDER,
    GUID_TFCAT_TIPCAP_COMLESS,
    GUID_TFCAT_TIPCAP_INPUTMODECOMPARTMENT,
    GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT,
    GUID_TFCAT_TIPCAP_SYSTRAYSUPPORT,
};


class Factory final : public ComObject<Factory, IClassFactory> {
public:
    ~Factory() = default;
    void* InterfaceFor(REFIID riid) {
        if (riid != IID_IUnknown && riid != IID_IClassFactory) return nullptr;
        return static_cast<IClassFactory*>(this);
    }
    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown* outer, REFIID riid, void** pp) override {
        if (outer) return CLASS_E_NOAGGREGATION;
        return CreateTip(riid, pp);
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL lock) override {
        if (lock) InterlockedIncrement(&g_locks);
        else InterlockedDecrement(&g_locks);
        return S_OK;
    }
};

// -- registration (run elevated by packaging/elevated.ps1) ----------

static HRESULT SetSz(HKEY root, const wchar_t* sub, const wchar_t* name, const wchar_t* val) {
    HKEY k = nullptr;
    LONG e = RegCreateKeyExW(root, sub, 0, nullptr, 0, KEY_WRITE, nullptr, &k, nullptr);
    if (e != ERROR_SUCCESS) return HRESULT_FROM_WIN32(e);
    e = RegSetValueExW(k, name, 0, REG_SZ, (const BYTE*)val, (DWORD)((wcslen(val) + 1) * 2));
    RegCloseKey(k);
    return HRESULT_FROM_WIN32(e);
}

static std::wstring GuidStr(const GUID& g) {
    wchar_t s[64];
    StringFromGUID2(g, s, 64);
    return s;
}

static std::wstring ClsidKey() { return L"Software\\Classes\\CLSID\\" + GuidStr(CLSID_YuragiTip); }

// The machine's registration only (every user's applications load the DLL).
static HRESULT RegisterCom() {
    std::wstring clsid = ClsidKey();
    HRESULT hr = SetSz(HKEY_LOCAL_MACHINE, clsid.c_str(), nullptr, L"ゆらぎ");
    if (FAILED(hr)) return hr;
    std::wstring inproc = clsid + L"\\InprocServer32";
    const std::wstring path = DllPath().wstring();
    hr = SetSz(HKEY_LOCAL_MACHINE, inproc.c_str(), nullptr, path.c_str());
    if (FAILED(hr)) return hr;
    return SetSz(HKEY_LOCAL_MACHINE, inproc.c_str(), L"ThreadingModel", L"Apartment");
}

static HRESULT RegisterCategories(BOOL add) {
    ComPtr<ITfCategoryMgr> cat;
    HRESULT hr = CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_ITfCategoryMgr, &cat);
    if (FAILED(hr)) return hr;
    for (const GUID& g : kCats) {
        HRESULT one = add ? cat->RegisterCategory(CLSID_YuragiTip, g, CLSID_YuragiTip)
                          : cat->UnregisterCategory(CLSID_YuragiTip, g, CLSID_YuragiTip);
        if (FAILED(one) && SUCCEEDED(hr)) hr = one;
    }
    return hr;
}

static HRESULT RegisterProfile(BOOL add) {
    // CorvusSKK / SampleIME: ProfileMgr only. The old Register+AddLanguageProfile
    // pair plus this API together made Win11 attach the wrong CJK engine.
    ComPtr<ITfInputProcessorProfileMgr> mgr;
    HRESULT hr = CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_ITfInputProcessorProfileMgr, &mgr);
    if (FAILED(hr) || !mgr) return FAILED(hr) ? hr : E_FAIL;
    LANGID ja = MAKELANGID(LANG_JAPANESE, SUBLANG_JAPANESE_JAPAN);
    if (add) {
        const std::wstring path = DllPath().wstring();
        hr = mgr->RegisterProfile(CLSID_YuragiTip, ja, GUID_YuragiProfile, L"ゆらぎ",
                                  (ULONG)wcslen(L"ゆらぎ"), path.c_str(), (ULONG)path.size(),
                                  (ULONG)-IDI_YURAGI,  // negative: a resource ID, as ExtractIcon reads it
                                  nullptr, 0, TRUE, 0);
        HRESULT categories = RegisterCategories(TRUE);
        return FAILED(hr) ? hr : categories;
    }
    // Categories first: UnregisterProfile deletes the TIP's whole key, categories
    // included, after which UnregisterCategory fails with E_FAIL.
    HRESULT categories = RegisterCategories(FALSE);
    hr = mgr->UnregisterProfile(CLSID_YuragiTip, ja, GUID_YuragiProfile, TF_URP_ALLPROFILES);
    return FAILED(categories) ? categories : hr;
}

BOOL APIENTRY DllMain(HINSTANCE h, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) g_hinst = h;
    return TRUE;
}

// A window class outlives the DLL that registered it: one left behind would point at the
// old WndProc when the DLL is loaded again elsewhere. With no Tip there are no windows.
STDAPI DllCanUnloadNow() {
    if (g_locks) return S_FALSE;
    UnregisterClassW(L"YuragiTip", g_hinst);
    UnregisterClassW(L"YuragiPopup", g_hinst);
    return S_OK;
}

STDAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, void** ppv) {
    if (!IsEqualCLSID(rclsid, CLSID_YuragiTip)) return CLASS_E_CLASSNOTAVAILABLE;
    ComPtr<Factory> f;
    f.Attach(new Factory());
    return f->QueryInterface(riid, ppv);
}

STDAPI DllRegisterServer() {
    HRESULT co = CoInitialize(nullptr);
    HRESULT hr = RegisterCom();
    if (SUCCEEDED(hr)) hr = RegisterProfile(TRUE);
    if (SUCCEEDED(co)) CoUninitialize();  // S_FALSE (already initialized) also counts
    return hr;
}

// Attempt COM cleanup even if removing the shared TSF profile fails.
// The profile is shared by the 32- and 64-bit builds (DESIGN「32 ビットのアプリ」): the
// second to be unregistered finds it gone, which is not a failure.
STDAPI DllUnregisterServer() {
    HRESULT co = CoInitialize(nullptr);
    std::wstring tip_key = L"Software\\Microsoft\\CTF\\TIP\\" + GuidStr(CLSID_YuragiTip);
    HKEY key = nullptr;
    HRESULT hr = S_OK;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, tip_key.c_str(), 0, KEY_READ, &key) == ERROR_SUCCESS) {
        RegCloseKey(key);
        hr = RegisterProfile(FALSE);
    }
    LONG e = RegDeleteTreeW(HKEY_LOCAL_MACHINE, ClsidKey().c_str());
    if (e != ERROR_SUCCESS && e != ERROR_FILE_NOT_FOUND && SUCCEEDED(hr)) hr = HRESULT_FROM_WIN32(e);
    if (SUCCEEDED(co)) CoUninitialize();  // S_FALSE (already initialized) also counts
    return hr;
}
