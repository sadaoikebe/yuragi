// The taskbar glyph (DESIGN「状態」).
#include "icons.h"

#include <algorithm>
#include <cstring>

// The taskbar input indicator (Windows 8+) shows only an item whose guidItem
// is GUID_LBI_INPUTMODE, drawn from its icon. The DLL has no icon resource,
// so the glyph is rendered at run time in the taskbar's foreground colour.
static bool TaskbarIsLight() {
    DWORD value = 0, size = sizeof(value);
    return RegGetValueW(HKEY_CURRENT_USER,
               L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize",
               L"SystemUsesLightTheme", RRF_RT_REG_DWORD, nullptr, &value, &size) == ERROR_SUCCESS
           && value != 0;
}
// Sized for the taskbar's scale, not this application's: in a DPI-unaware application
// GetSystemMetrics answers at 96 dpi (16 px) while a 150 % taskbar shows 24 px.
HICON MakeModeIcon(const wchar_t* glyph, bool faint) {
    UINT dpi = GetDpiForWindow(FindWindowW(L"Shell_TrayWnd", nullptr));
    if (!dpi) dpi = GetDpiForSystem();  // no taskbar (Explorer restarting)
    int cx = GetSystemMetricsForDpi(SM_CXSMICON, dpi), cy = GetSystemMetricsForDpi(SM_CYSMICON, dpi);
    BITMAPINFO bi{};
    bi.bmiHeader.biSize = sizeof(bi.bmiHeader);
    bi.bmiHeader.biWidth = cx; bi.bmiHeader.biHeight = -cy;
    bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
    void* bits = nullptr;
    HDC screen = GetDC(nullptr);
    HDC dc = CreateCompatibleDC(screen);
    HBITMAP color = CreateDIBSection(screen, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
    ReleaseDC(nullptr, screen);
    if (!dc || !color || !bits) {
        if (color) DeleteObject(color);
        if (dc) DeleteDC(dc);
        return nullptr;
    }
    HGDIOBJ old_bmp = SelectObject(dc, color);
    // White glyph on black; its grey level becomes the alpha below. The font is as tall
    // as the icon; the glyph is drawn once to find its ink, then again centred on the
    // ink (centring the text line leaves it small and low, the line has leading).
    HFONT font = CreateFontW(-cy, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                             DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                             ANTIALIASED_QUALITY, DEFAULT_PITCH, L"Yu Gothic UI");
    HGDIOBJ old_font = SelectObject(dc, font);
    SetBkMode(dc, TRANSPARENT);
    SetTextColor(dc, RGB(255, 255, 255));
    auto draw = [&](int dx, int dy) {
        memset(bits, 0, (size_t)cx * cy * 4);
        RECT rc{dx, dy, cx + dx, cy + dy};
        DrawTextW(dc, glyph, -1, &rc, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
        GdiFlush();
    };
    draw(0, 0);
    int left = cx, top = cy, right = -1, bottom = -1;
    const BYTE* ink = static_cast<const BYTE*>(bits);
    for (int y = 0; y < cy; ++y)
        for (int x = 0; x < cx; ++x, ink += 4)
            if (ink[0] | ink[1] | ink[2]) {
                left = (std::min)(left, x); right = (std::max)(right, x);
                top = (std::min)(top, y); bottom = (std::max)(bottom, y);
            }
    if (right >= 0) draw((cx - 1 - right - left) / 2, (cy - 1 - bottom - top) / 2);
    SelectObject(dc, old_font);
    DeleteObject(font);
    SelectObject(dc, old_bmp);
    DeleteDC(dc);
    BYTE fg = TaskbarIsLight() ? 0 : 255;
    auto* px = static_cast<BYTE*>(bits);
    for (int i = 0; i < cx * cy; ++i, px += 4) {
        BYTE a = (std::max)(px[0], (std::max)(px[1], px[2]));
        if (faint) a = (BYTE)(a * 2 / 5);  // "ゆ" drawn faint while preparing
        px[0] = px[1] = px[2] = fg; px[3] = a;
    }
    HBITMAP mask = CreateBitmap(cx, cy, 1, 1, nullptr);
    ICONINFO ii{};
    ii.fIcon = TRUE; ii.hbmColor = color; ii.hbmMask = mask;
    HICON icon = mask ? CreateIconIndirect(&ii) : nullptr;
    if (mask) DeleteObject(mask);
    DeleteObject(color);
    return icon;
}
