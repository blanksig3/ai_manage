#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <shlwapi.h>
#include <shellapi.h>
#include <knownfolders.h>
#include <new>
#include <string>

#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "shlwapi.lib")
#pragma comment(lib, "user32.lib")

// {7A4B2E19-6D3C-4F8A-9E51-3C8B0D2F4A61}
static const CLSID CLSID_AITerminalExplorerCommand = {
    0x7a4b2e19, 0x6d3c, 0x4f8a, { 0x9e, 0x51, 0x3c, 0x8b, 0x0d, 0x2f, 0x4a, 0x61 }
};

static HINSTANCE g_hModule = nullptr;
static LONG g_cRefModule = 0;

static std::wstring GetModuleDirectory() {
    wchar_t path[MAX_PATH * 4] = {};
    DWORD len = GetModuleFileNameW(g_hModule, path, ARRAYSIZE(path));
    if (len == 0 || len >= ARRAYSIZE(path)) {
        return L"";
    }
    std::wstring full(path, len);
    size_t pos = full.find_last_of(L"\\/");
    if (pos == std::wstring::npos) {
        return L"";
    }
    return full.substr(0, pos);
}

static bool FileExists(const std::wstring& path) {
    if (path.empty()) return false;
    DWORD attrs = GetFileAttributesW(path.c_str());
    return (attrs != INVALID_FILE_ATTRIBUTES) && !(attrs & FILE_ATTRIBUTE_DIRECTORY);
}

static std::wstring ExpandEnv(const wchar_t* input) {
    DWORD needed = ExpandEnvironmentStringsW(input, nullptr, 0);
    if (needed == 0) return L"";
    std::wstring out(needed, L'\0');
    DWORD written = ExpandEnvironmentStringsW(input, &out[0], needed);
    if (written == 0) return L"";
    while (!out.empty() && out.back() == L'\0') {
        out.pop_back();
    }
    return out;
}

static std::wstring ReadIniValue(const std::wstring& iniPath, const wchar_t* key, const wchar_t* fallback) {
    wchar_t buf[MAX_PATH * 4] = {};
    GetPrivateProfileStringW(L"Launcher", key, fallback, buf, ARRAYSIZE(buf), iniPath.c_str());
    return std::wstring(buf);
}

static std::wstring ResolveWindowsTerminal() {
    // 1. Always prefer versionless Windows App Execution Aliases so Store auto-updates never break launch.
    const wchar_t* aliases[] = {
        L"%LOCALAPPDATA%\\Microsoft\\WindowsApps\\wt.exe",
        L"%LOCALAPPDATA%\\Microsoft\\WindowsApps\\Microsoft.WindowsTerminal_8wekyb3d8bbwe\\wt.exe"
    };
    for (const wchar_t* alias : aliases) {
        std::wstring expanded = ExpandEnv(alias);
        if (FileExists(expanded)) {
            return expanded;
        }
    }
    // 2. Dynamic PATH lookup at runtime (safe because resolved on every click, never cached).
    wchar_t found[MAX_PATH * 4] = {};
    DWORD n = SearchPathW(nullptr, L"wt.exe", nullptr, ARRAYSIZE(found), found, nullptr);
    if (n > 0 && n < ARRAYSIZE(found) && FileExists(found)) {
        return std::wstring(found, n);
    }
    return L"";
}

static std::wstring ResolveShellExe(const std::wstring& configuredShell) {
    if (FileExists(configuredShell)) {
        return configuredShell;
    }
    wchar_t found[MAX_PATH * 4] = {};
    if (SearchPathW(nullptr, L"pwsh.exe", nullptr, ARRAYSIZE(found), found, nullptr) > 0 && FileExists(found)) {
        return std::wstring(found);
    }
    std::wstring winPs = ExpandEnv(L"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe");
    if (FileExists(winPs)) {
        return winPs;
    }
    return L"powershell.exe";
}

static std::wstring ResolvePickerPath(const std::wstring& configuredPicker) {
    if (FileExists(configuredPicker)) {
        return configuredPicker;
    }
    return ExpandEnv(L"%USERPROFILE%\\.local\\bin\\ai-picker.ps1");
}

static std::wstring EscapeForWtArg(const std::wstring& s) {
    std::wstring out;
    out.reserve(s.size());
    for (wchar_t ch : s) {
        if (ch == L';') {
            out.append(L"\\;");
        } else {
            out.push_back(ch);
        }
    }
    return out;
}

static std::wstring SanitizeDirArg(const std::wstring& rawDir) {
    std::wstring dir = rawDir;
    while (dir.size() > 3 && (dir.back() == L'\\' || dir.back() == L'/')) {
        dir.pop_back();
    }
    // Prevent trailing backslash escaping the closing quote for drive roots like C:\ -> C:\.
    if (dir.size() == 3 && dir[1] == L':' && dir[2] == L'\\') {
        dir.push_back(L'.');
    }
    return dir;
}

class AITerminalExplorerCommand final : public IExplorerCommand, public IObjectWithSite {
public:
    AITerminalExplorerCommand() : m_cRef(1), m_site(nullptr) {
        InterlockedIncrement(&g_cRefModule);
    }

    ~AITerminalExplorerCommand() {
        if (m_site) {
            m_site->Release();
            m_site = nullptr;
        }
        InterlockedDecrement(&g_cRefModule);
    }

    // IUnknown
    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IExplorerCommand)) {
            *ppv = static_cast<IExplorerCommand*>(this);
        } else if (IsEqualIID(riid, IID_IObjectWithSite)) {
            *ppv = static_cast<IObjectWithSite*>(this);
        } else {
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override {
        return InterlockedIncrement(&m_cRef);
    }

    IFACEMETHODIMP_(ULONG) Release() override {
        ULONG ref = InterlockedDecrement(&m_cRef);
        if (ref == 0) {
            delete this;
        }
        return ref;
    }

    // IObjectWithSite
    IFACEMETHODIMP SetSite(IUnknown* pUnkSite) override {
        if (m_site) {
            m_site->Release();
            m_site = nullptr;
        }
        m_site = pUnkSite;
        if (m_site) {
            m_site->AddRef();
        }
        return S_OK;
    }

    IFACEMETHODIMP GetSite(REFIID riid, void** ppvSite) override {
        if (!ppvSite) return E_POINTER;
        *ppvSite = nullptr;
        if (!m_site) return E_FAIL;
        return m_site->QueryInterface(riid, ppvSite);
    }

    // IExplorerCommand
    IFACEMETHODIMP GetTitle(IShellItemArray* /*psiItemArray*/, LPWSTR* ppszName) override {
        if (!ppszName) return E_INVALIDARG;
        std::wstring iniPath = GetModuleDirectory() + L"\\launcher-config.ini";
        std::wstring title = ReadIniValue(iniPath, L"MenuTitle", L"\u5728\u6B64\u6253\u5F00 AI \u7EC8\u7AEF");
        if (title.empty()) {
            title = L"\u5728\u6B64\u6253\u5F00 AI \u7EC8\u7AEF";
        }
        return SHStrDupW(title.c_str(), ppszName);
    }

    IFACEMETHODIMP GetIcon(IShellItemArray* /*psiItemArray*/, LPWSTR* ppszIcon) override {
        if (!ppszIcon) return E_INVALIDARG;
        std::wstring iconFile = GetModuleDirectory() + L"\\ai-terminal.ico";
        if (FileExists(iconFile)) {
            std::wstring spec = iconFile + L",0";
            return SHStrDupW(spec.c_str(), ppszIcon);
        }
        return SHStrDupW(L"%SystemRoot%\\System32\\imageres.dll,-5323", ppszIcon);
    }

    IFACEMETHODIMP GetToolTip(IShellItemArray* /*psiItemArray*/, LPWSTR* ppszInfotip) override {
        if (!ppszInfotip) return E_INVALIDARG;
        return SHStrDupW(L"\u5728\u5F53\u524D\u76EE\u5F55\u542F\u52A8 AI \u7EC8\u7AEF\u9009\u62E9\u5668", ppszInfotip);
    }

    IFACEMETHODIMP GetCanonicalName(GUID* pguidCommandName) override {
        if (!pguidCommandName) return E_INVALIDARG;
        *pguidCommandName = CLSID_AITerminalExplorerCommand;
        return S_OK;
    }

    IFACEMETHODIMP GetState(IShellItemArray* psiItemArray, BOOL /*fOkToBeSlow*/, EXPCMDSTATE* pCmdState) override {
        if (!pCmdState) return E_INVALIDARG;
        *pCmdState = ECS_ENABLED;
        if (psiItemArray) {
            DWORD count = 0;
            if (SUCCEEDED(psiItemArray->GetCount(&count))) {
                if (count > 1) {
                    *pCmdState = ECS_HIDDEN;
                    return S_OK;
                }
                if (count == 1) {
                    IShellItem* psi = nullptr;
                    if (SUCCEEDED(psiItemArray->GetItemAt(0, &psi)) && psi) {
                        SFGAOF attrs = 0;
                        HRESULT hr = psi->GetAttributes(SFGAO_FILESYSTEM | SFGAO_FOLDER, &attrs);
                        psi->Release();
                        if (FAILED(hr) || (attrs & (SFGAO_FILESYSTEM | SFGAO_FOLDER)) != (SFGAO_FILESYSTEM | SFGAO_FOLDER)) {
                            *pCmdState = ECS_HIDDEN;
                            return S_OK;
                        }
                    }
                }
            }
        }
        return S_OK;
    }

    IFACEMETHODIMP Invoke(IShellItemArray* psiItemArray, IBindCtx* /*pbc*/) override {
        std::wstring rawDir = ResolveTargetDirectory(psiItemArray);
        if (rawDir.empty()) {
            return E_FAIL;
        }

        DWORD attrs = GetFileAttributesW(rawDir.c_str());
        if (attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY)) {
            size_t pos = rawDir.find_last_of(L"\\/");
            if (pos != std::wstring::npos) {
                rawDir.resize(pos);
            }
        }

        std::wstring dirArg = SanitizeDirArg(rawDir);
        std::wstring iniPath = GetModuleDirectory() + L"\\launcher-config.ini";
        std::wstring pickerPath = ResolvePickerPath(ReadIniValue(iniPath, L"PickerPath", L""));
        std::wstring shellPath = ResolveShellExe(ReadIniValue(iniPath, L"ShellPath", L""));
        std::wstring wtPath = ResolveWindowsTerminal();

        std::wstring exeToRun;
        std::wstring params;
        if (!wtPath.empty()) {
            std::wstring wtDirArg = EscapeForWtArg(dirArg);
            std::wstring wtShellPath = EscapeForWtArg(shellPath);
            std::wstring wtPickerPath = EscapeForWtArg(pickerPath);
            exeToRun = wtPath;
            params = L"-d \"" + wtDirArg + L"\" \"" + wtShellPath +
                     L"\" -NoExit -NoProfile -ExecutionPolicy Bypass -File \"" +
                     wtPickerPath + L"\" -WorkingDir \"" + wtDirArg + L"\"";
        } else {
            exeToRun = shellPath;
            params = L"-NoExit -NoProfile -ExecutionPolicy Bypass -File \"" +
                     pickerPath + L"\" -WorkingDir \"" + dirArg + L"\"";
        }

        SHELLEXECUTEINFOW sei = {};
        sei.cbSize = sizeof(sei);
        sei.fMask = SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI;
        sei.lpVerb = L"open";
        sei.lpFile = exeToRun.c_str();
        sei.lpParameters = params.c_str();
        sei.lpDirectory = rawDir.c_str();
        sei.nShow = SW_SHOWNORMAL;

        if (!ShellExecuteExW(&sei)) {
            return HRESULT_FROM_WIN32(GetLastError());
        }
        return S_OK;
    }

    IFACEMETHODIMP GetFlags(EXPCMDFLAGS* pFlags) override {
        if (!pFlags) return E_INVALIDARG;
        *pFlags = ECF_DEFAULT;
        return S_OK;
    }

    IFACEMETHODIMP EnumSubCommands(IEnumExplorerCommand** ppEnum) override {
        if (!ppEnum) return E_INVALIDARG;
        *ppEnum = nullptr;
        return E_NOTIMPL;
    }

private:
    std::wstring ResolveTargetDirectory(IShellItemArray* psiItemArray) {
        if (psiItemArray) {
            DWORD count = 0;
            if (SUCCEEDED(psiItemArray->GetCount(&count)) && count > 0) {
                IShellItem* psi = nullptr;
                if (SUCCEEDED(psiItemArray->GetItemAt(0, &psi)) && psi) {
                    PWSTR path = nullptr;
                    if (SUCCEEDED(psi->GetDisplayName(SIGDN_FILESYSPATH, &path)) && path) {
                        std::wstring result(path);
                        CoTaskMemFree(path);
                        psi->Release();
                        return result;
                    }
                    psi->Release();
                }
            }
        }

        if (m_site) {
            IShellBrowser* browser = nullptr;
            if (SUCCEEDED(IUnknown_QueryService(m_site, SID_STopLevelBrowser, IID_PPV_ARGS(&browser))) && browser) {
                IShellView* view = nullptr;
                if (SUCCEEDED(browser->QueryActiveShellView(&view)) && view) {
                    IFolderView2* folderView = nullptr;
                    if (SUCCEEDED(view->QueryInterface(IID_PPV_ARGS(&folderView))) && folderView) {
                        IPersistFolder2* persistFolder = nullptr;
                        if (SUCCEEDED(folderView->GetFolder(IID_PPV_ARGS(&persistFolder))) && persistFolder) {
                            PIDLIST_ABSOLUTE pidl = nullptr;
                            if (SUCCEEDED(persistFolder->GetCurFolder(&pidl)) && pidl) {
                                wchar_t buf[MAX_PATH * 4] = {};
                                if (SHGetPathFromIDListW(pidl, buf) && buf[0] != L'\0') {
                                    CoTaskMemFree(pidl);
                                    persistFolder->Release();
                                    folderView->Release();
                                    view->Release();
                                    browser->Release();
                                    return std::wstring(buf);
                                }
                                CoTaskMemFree(pidl);
                            }
                            persistFolder->Release();
                        }
                        folderView->Release();
                    }
                    view->Release();
                }
                browser->Release();
            }
        }

        PWSTR desktopPath = nullptr;
        if (SUCCEEDED(SHGetKnownFolderPath(FOLDERID_Desktop, 0, nullptr, &desktopPath)) && desktopPath) {
            std::wstring result(desktopPath);
            CoTaskMemFree(desktopPath);
            return result;
        }
        return L"";
    }

    LONG m_cRef;
    IUnknown* m_site;
};

class AITerminalClassFactory final : public IClassFactory {
public:
    AITerminalClassFactory() : m_cRef(1) {
        InterlockedIncrement(&g_cRefModule);
    }

    ~AITerminalClassFactory() {
        InterlockedDecrement(&g_cRefModule);
    }

    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IClassFactory)) {
            *ppv = static_cast<IClassFactory*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override {
        return InterlockedIncrement(&m_cRef);
    }

    IFACEMETHODIMP_(ULONG) Release() override {
        ULONG ref = InterlockedDecrement(&m_cRef);
        if (ref == 0) {
            delete this;
        }
        return ref;
    }

    IFACEMETHODIMP CreateInstance(IUnknown* pUnkOuter, REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        *ppv = nullptr;
        if (pUnkOuter != nullptr) return CLASS_E_NOAGGREGATION;
        AITerminalExplorerCommand* cmd = new (std::nothrow) AITerminalExplorerCommand();
        if (!cmd) return E_OUTOFMEMORY;
        HRESULT hr = cmd->QueryInterface(riid, ppv);
        cmd->Release();
        return hr;
    }

    IFACEMETHODIMP LockServer(BOOL fLock) override {
        if (fLock) {
            InterlockedIncrement(&g_cRefModule);
        } else {
            InterlockedDecrement(&g_cRefModule);
        }
        return S_OK;
    }

private:
    LONG m_cRef;
};

BOOL APIENTRY DllMain(HINSTANCE hModule, DWORD reason, LPVOID /*reserved*/) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_hModule = hModule;
        DisableThreadLibraryCalls(hModule);
    }
    return TRUE;
}

STDAPI DllCanUnloadNow() {
    return (g_cRefModule == 0) ? S_OK : S_FALSE;
}

STDAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, LPVOID* ppv) {
    if (!ppv) return E_POINTER;
    *ppv = nullptr;
    if (!IsEqualCLSID(rclsid, CLSID_AITerminalExplorerCommand)) {
        return CLASS_E_CLASSNOTAVAILABLE;
    }
    AITerminalClassFactory* factory = new (std::nothrow) AITerminalClassFactory();
    if (!factory) return E_OUTOFMEMORY;
    HRESULT hr = factory->QueryInterface(riid, ppv);
    factory->Release();
    return hr;
}
