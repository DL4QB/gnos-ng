/*
 * gnos-ng portable launcher (Windows, x86_64).
 *
 * - GUI-Programm (-Wl,--subsystem,windows): im Normalbetrieb kein
 *   Konsolenfenster; startet python.exe mit --background und CREATE_NO_WINDOW
 * - startet Mercury, falls Port 8300 nicht offen ist; sucht mercury.exe
 *   auch in Unterordnern (z. B. mercury\mercury-1.9.24\) und im
 *   verwalteten Ordner %LOCALAPPDATA%\gnos-ng\mercury
 * - meldet sichtbar, wenn mercury.exe oder etc\mercury.ini fehlt
 * - beendet Mercury beim Verlassen, wenn es selbst gestartet wurde
 * - Exit-Code 75 von python.exe startet in einer Schleife neu (ohne Browser)
 * - bei anderem Fehler-Exit-Code != 0: MessageBox mit Ende von var\console.log
 * - --terminal: sichtbare Konsole mit --ui textual --terminal
 * - sonstige CLI-Argumente: Konsole anhaengen/anlegen und an python durchreichen
 *
 * Erststart: fehlt etc\gnos.ini, wird Setup.exe aus demselben Ordner
 * gestartet ("--from-launcher"). Danach laeuft der Start normal weiter.
 */
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <shellapi.h>
#include <tlhelp32.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include <wctype.h>

#define APP_TITLE L"gnos-ng"

static void get_dir(wchar_t *out, DWORD size) {
    DWORD n = GetModuleFileNameW(NULL, out, size);
    if (n == 0 || n >= size) {
        out[0] = 0;
        return;
    }
    wchar_t *p = wcsrchr(out, L'\\');
    if (p) *p = 0;
}

static int file_exists(const wchar_t *path) {
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

/* Sucht mercury.exe direkt in root und eine Ebene tiefer. */
static int find_mercury_in(const wchar_t *root, wchar_t *out, size_t count) {
    wchar_t path[MAX_PATH];
    wchar_t pattern[MAX_PATH];
    WIN32_FIND_DATAW fd;
    HANDLE h;

    _snwprintf(path, MAX_PATH, L"%ls\\mercury.exe", root);
    path[MAX_PATH - 1] = 0;
    if (file_exists(path)) {
        _snwprintf(out, count, L"%ls", path);
        out[count - 1] = 0;
        return 1;
    }

    _snwprintf(pattern, MAX_PATH, L"%ls\\*", root);
    pattern[MAX_PATH - 1] = 0;
    h = FindFirstFileW(pattern, &fd);
    if (h == INVALID_HANDLE_VALUE) return 0;
    do {
        if (!(fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) continue;
        if (wcscmp(fd.cFileName, L".") == 0 ||
            wcscmp(fd.cFileName, L"..") == 0) continue;
        _snwprintf(path, MAX_PATH, L"%ls\\%ls\\mercury.exe",
                   root, fd.cFileName);
        path[MAX_PATH - 1] = 0;
        if (file_exists(path)) {
            _snwprintf(out, count, L"%ls", path);
            out[count - 1] = 0;
            FindClose(h);
            return 1;
        }
    } while (FindNextFileW(h, &fd));
    FindClose(h);
    return 0;
}

/* Sucht mercury.exe in <dir>\\mercury und im verwalteten Ordner
   %LOCALAPPDATA%\\gnos-ng\\mercury, jeweils auch eine Ebene tiefer
   (z. B. mercury\\mercury-1.9.24\\). */
static int find_mercury(const wchar_t *dir, wchar_t *out, size_t count) {
    wchar_t root[MAX_PATH];
    _snwprintf(root, MAX_PATH, L"%ls\\mercury", dir);
    root[MAX_PATH - 1] = 0;
    if (find_mercury_in(root, out, count)) return 1;
    const wchar_t *local = _wgetenv(L"LOCALAPPDATA");
    if (local && *local) {
        _snwprintf(root, MAX_PATH, L"%ls\\gnos-ng\\mercury", local);
        root[MAX_PATH - 1] = 0;
        if (find_mercury_in(root, out, count)) return 1;
    }
    return 0;
}

static void join(wchar_t *out, size_t count, const wchar_t *dir, const wchar_t *rel) {
    _snwprintf(out, count, L"%ls\\%ls", dir, rel);
    out[count - 1] = 0;
}

static HANDLE g_job = NULL;

static BOOL WINAPI on_console(DWORD type) {
    /* Fenster schliessen, Abmelden, Herunterfahren: Mercury sicher beenden. */
    if (type == CTRL_CLOSE_EVENT || type == CTRL_LOGOFF_EVENT ||
        type == CTRL_SHUTDOWN_EVENT || type == CTRL_C_EVENT ||
        type == CTRL_BREAK_EVENT) {
        if (g_job) TerminateJobObject(g_job, 0);
        return TRUE;
    }
    return FALSE;
}

/* Liegt die Datei im Ordner folder (oder darunter)?  Der reine Anfangsvergleich
 * reicht nicht: "gnos-ng-updates" beginnt auch mit "gnos-ng". */
static int path_inside(const wchar_t *path, const wchar_t *folder) {
    size_t n = wcslen(folder);
    if (n == 0 || _wcsnicmp(path, folder, n) != 0) return 0;
    return folder[n - 1] == L'\\' || path[n] == L'\\';
}

/* Prueft, ob bereits ein gnos-ng.exe oder python.exe DIESER Installation laeuft. */
static int find_running_launcher(const wchar_t *dir, DWORD self_pid,
                                 DWORD *pid_launcher, DWORD *pid_python) {
    *pid_launcher = 0;
    *pid_python = 0;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return 0;
    PROCESSENTRY32W pe;
    memset(&pe, 0, sizeof(pe));
    pe.dwSize = sizeof(pe);
    if (Process32FirstW(snap, &pe)) {
        do {
            if (pe.th32ProcessID == self_pid) continue;
            int is_launcher = (_wcsicmp(pe.szExeFile, L"gnos-ng.exe") == 0);
            int is_python = (_wcsicmp(pe.szExeFile, L"python.exe") == 0);
            if (!is_launcher && !is_python) continue;
            HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE,
                                   pe.th32ProcessID);
            if (!h) continue;
            wchar_t img[MAX_PATH];
            DWORD len = MAX_PATH;
            if (QueryFullProcessImageNameW(h, 0, img, &len) &&
                path_inside(img, dir)) {
                if (is_launcher && *pid_launcher == 0)
                    *pid_launcher = pe.th32ProcessID;
                if (is_python && *pid_python == 0)
                    *pid_python = pe.th32ProcessID;
            }
            CloseHandle(h);
        } while (Process32NextW(snap, &pe));
    }
    CloseHandle(snap);
    return (*pid_launcher != 0 || *pid_python != 0);
}

static int port_open(unsigned short port) {
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) return 0;
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) { WSACleanup(); return 0; }
    u_long nb = 1;
    ioctlsocket(s, FIONBIO, &nb);
    struct sockaddr_in a;
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    a.sin_addr.s_addr = inet_addr("127.0.0.1");
    connect(s, (struct sockaddr *)&a, sizeof(a));
    fd_set wf, ef;
    FD_ZERO(&wf); FD_SET(s, &wf);
    FD_ZERO(&ef); FD_SET(s, &ef);
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 300000;
    int rc = select(0, NULL, &wf, &ef, &tv);
    int ok = 0;
    if (rc > 0) {
        int err = 0;
        int len = sizeof(err);
        if (FD_ISSET(s, &wf) &&
            getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&err, &len) == 0 &&
            err == 0) {
            ok = 1;
        }
    }
    closesocket(s);
    WSACleanup();
    return ok;
}

static int spawn(const wchar_t *cmdline, const wchar_t *cwd, int hidden,
                 PROCESS_INFORMATION *pi_out) {
    wchar_t *buf = _wcsdup(cmdline);
    if (!buf) return -1;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    if (hidden) {
        si.dwFlags = STARTF_USESHOWWINDOW;
        si.wShowWindow = SW_HIDE;
    }
    memset(&pi, 0, sizeof(pi));
    DWORD flags = hidden ? CREATE_NO_WINDOW : 0;
    if (!CreateProcessW(NULL, buf, NULL, NULL, TRUE, flags, NULL, cwd, &si, &pi)) {
        free(buf);
        return -1;
    }
    free(buf);
    if (g_job) AssignProcessToJobObject(g_job, pi.hProcess);
    *pi_out = pi;
    return 0;
}

static int run_wait(const wchar_t *cmdline, const wchar_t *cwd, int hidden) {
    PROCESS_INFORMATION pi;
    if (spawn(cmdline, cwd, hidden, &pi) != 0) return -1;
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 0;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}

static const wchar_t *extra_args(void) {
    const wchar_t *cl = GetCommandLineW();
    if (*cl == L'"') {
        cl++;
        while (*cl && *cl != L'"') cl++;
        if (*cl == L'"') cl++;
    } else {
        while (*cl && *cl != L' ' && *cl != L'\t') cl++;
    }
    while (*cl == L' ' || *cl == L'\t') cl++;
    return cl;
}


/* Startparameter --modem (seit 0.27.0): 1 = ax25/direwolf, 2 = mercury,
 * 0 = keiner.  Akzeptiert "--modem X" und "--modem=X". */
static int forced_modem(const wchar_t *extra) {
    if (!extra || !*extra) return 0;
    if (wcsstr(extra, L"--modem ax25") || wcsstr(extra, L"--modem=ax25") ||
        wcsstr(extra, L"--modem direwolf") ||
        wcsstr(extra, L"--modem=direwolf"))
        return 1;
    if (wcsstr(extra, L"--modem mercury") || wcsstr(extra, L"--modem=mercury"))
        return 2;
    return 0;
}

/* Liest einen Wert aus einer INI-Datei (Sektion und Schluessel ohne Beachtung
 * der Gross-/Kleinschreibung).  Rueckgabe 1 bei Treffer, sonst 0. */
static int ini_get(const wchar_t *cfg, const char *section, const char *key,
                   char *out, size_t n) {
    if (!out || n == 0) return 0;
    out[0] = 0;
    FILE *f = _wfopen(cfg, L"rb");
    if (!f) return 0;
    char line[512];
    int in_section = 0;
    int first = 1;
    size_t key_len = strlen(key);
    while (fgets(line, sizeof(line), f)) {
        char *p = line;
        if (first) {
            first = 0;
            if ((unsigned char)p[0] == 0xEF &&
                (unsigned char)p[1] == 0xBB &&
                (unsigned char)p[2] == 0xBF) {
                p += 3;
            }
        }
        while (*p == ' ' || *p == '\t') p++;
        if (*p == 0 || *p == '\r' || *p == '\n' || *p == ';' || *p == '#')
            continue;
        if (*p == '[') {
            char *rb = strchr(p + 1, ']');
            if (!rb) { in_section = 0; continue; }
            *rb = 0;
            char *s = p + 1;
            while (*s == ' ' || *s == '\t') s++;
            char *e = s + strlen(s);
            while (e > s && (e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
            in_section = (_stricmp(s, section) == 0);
            continue;
        }
        if (!in_section) continue;
        char *eq = strchr(p, '=');
        if (!eq) continue;
        char *ke = eq;
        while (ke > p && (ke[-1] == ' ' || ke[-1] == '\t')) ke--;
        if ((size_t)(ke - p) != key_len || _strnicmp(p, key, key_len) != 0)
            continue;
        char *v = eq + 1;
        while (*v == ' ' || *v == '\t') v++;
        char *ve = v + strlen(v);
        while (ve > v && (ve[-1] == ' ' || ve[-1] == '\t' ||
                          ve[-1] == '\r' || ve[-1] == '\n')) {
            *--ve = 0;
        }
        snprintf(out, n, "%s", v);
        out[n - 1] = 0;
        fclose(f);
        return 1;
    }
    fclose(f);
    return 0;
}

static int is_ini_true(const char *val) {
    return _stricmp(val, "yes") == 0 || _stricmp(val, "true") == 0 ||
           strcmp(val, "1") == 0 || _stricmp(val, "on") == 0;
}

static int is_ini_false(const char *val) {
    return _stricmp(val, "no") == 0 || _stricmp(val, "false") == 0 ||
           strcmp(val, "0") == 0 || _stricmp(val, "off") == 0;
}

/* Reine MeshCom-Station?  etc\gnos.ini mit "transport = none" (Setup:
 * "Nur MeshCom"): dann Mercury weder suchen noch starten noch anmahnen. */
static int mesh_only(const wchar_t *cfg) {
    char val[64];
    if (!ini_get(cfg, "mercury", "transport", val, sizeof(val))) return 0;
    return _stricmp(val, "none") == 0 || _stricmp(val, "off") == 0;
}

/* Stellt fuer CLI-Unterbefehle (--version, --print-config, ...) eine Konsole
 * bereit, sofern stdout/stderr nicht bereits in eine Datei oder Pipe umgeleitet
 * wurden (z. B. Aufruf durch den Updater). */
static void ensure_console_for_cli(void) {
    DWORD out_type = GetFileType(GetStdHandle(STD_OUTPUT_HANDLE));
    DWORD err_type = GetFileType(GetStdHandle(STD_ERROR_HANDLE));
    if (out_type != FILE_TYPE_UNKNOWN || err_type != FILE_TYPE_UNKNOWN) {
        return;
    }
    if (!AttachConsole(ATTACH_PARENT_PROCESS)) {
        AllocConsole();
    }
    SetConsoleOutputCP(CP_UTF8);
    SetConsoleCP(CP_UTF8);
}

/* Erzeugt einen pro Programmordner eindeutigen Mutex-Namen gegen schnelle
 * Doppelklicks. */
static void build_mutex_name(const wchar_t *dir, wchar_t *out, size_t count) {
    unsigned long long hash = 14695981039346656037ULL;
    for (const wchar_t *p = dir; *p; p++) {
        wint_t ch = towlower(*p);
        hash ^= (unsigned long long)(ch & 0xFFFF);
        hash *= 1099511628211ULL;
    }
    _snwprintf(out, count, L"Local\\gnos-ng-launch-%016llx", hash);
    out[count - 1] = 0;
}

/* Prueft, ob flag als eigenes Token in extra vorkommt, und schreibt die
 * uebrigen Argumente nach out. */
static int strip_flag(const wchar_t *extra, const wchar_t *flag,
                      wchar_t *out, size_t count) {
    if (out && count > 0) out[0] = 0;
    if (!extra || !*extra) return 0;
    size_t flen = wcslen(flag);
    size_t opos = 0;
    int found = 0;
    const wchar_t *p = extra;
    while (*p) {
        while (*p == L' ' || *p == L'\t') p++;
        if (!*p) break;
        const wchar_t *start = p;
        int in_q = 0;
        while (*p && (in_q || (*p != L' ' && *p != L'\t'))) {
            if (*p == L'"') in_q = !in_q;
            p++;
        }
        size_t tlen = (size_t)(p - start);
        if (tlen == flen && _wcsnicmp(start, flag, flen) == 0) {
            found = 1;
            continue;
        }
        if (out && count > 0) {
            if (opos > 0 && opos + 1 < count) out[opos++] = L' ';
            for (size_t i = 0; i < tlen && opos + 1 < count; i++) {
                out[opos++] = start[i];
            }
            out[opos] = 0;
        }
    }
    return found;
}

/* Oeffnet var\console.log mit vererbbarem Handle fuer stdout/stderr von python. */
static HANDLE open_console_log(const wchar_t *dir, wchar_t *log_path, size_t count) {
    wchar_t var_dir[MAX_PATH];
    join(var_dir, MAX_PATH, dir, L"var");
    CreateDirectoryW(var_dir, NULL);
    join(log_path, count, dir, L"var\\console.log");

    SECURITY_ATTRIBUTES sa;
    memset(&sa, 0, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.lpSecurityDescriptor = NULL;
    sa.bInheritHandle = TRUE;

    return CreateFileW(log_path, GENERIC_WRITE,
                       FILE_SHARE_READ | FILE_SHARE_WRITE,
                       &sa, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
}

/* Startet python.exe unsichtbar im Hintergrund und leitet stdout/stderr um. */
static int run_wait_bg(const wchar_t *cmdline, const wchar_t *cwd, HANDLE hLog) {
    wchar_t *buf = _wcsdup(cmdline);
    if (!buf) return -1;

    SECURITY_ATTRIBUTES sa;
    memset(&sa, 0, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.lpSecurityDescriptor = NULL;
    sa.bInheritHandle = TRUE;
    HANDLE hNul = CreateFileW(L"NUL", GENERIC_READ,
                              FILE_SHARE_READ | FILE_SHARE_WRITE,
                              &sa, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW | STARTF_USESTDHANDLES;
    si.wShowWindow = SW_HIDE;
    si.hStdInput = (hNul != INVALID_HANDLE_VALUE) ? hNul : GetStdHandle(STD_INPUT_HANDLE);
    si.hStdOutput = (hLog != INVALID_HANDLE_VALUE) ? hLog : GetStdHandle(STD_OUTPUT_HANDLE);
    si.hStdError = (hLog != INVALID_HANDLE_VALUE) ? hLog : GetStdHandle(STD_ERROR_HANDLE);

    memset(&pi, 0, sizeof(pi));
    BOOL ok = CreateProcessW(NULL, buf, NULL, NULL, TRUE, CREATE_NO_WINDOW,
                             NULL, cwd, &si, &pi);
    free(buf);
    if (hNul != INVALID_HANDLE_VALUE) CloseHandle(hNul);
    if (!ok) return -1;

    if (g_job) AssignProcessToJobObject(g_job, pi.hProcess);
    DWORD code = -1;
    if (WaitForSingleObject(pi.hProcess, INFINITE) == WAIT_OBJECT_0) {
        GetExitCodeProcess(pi.hProcess, &code);
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}

/* Startet python.exe im --terminal-Modus mit eigener sichtbarer Konsole. */
static int run_wait_terminal(const wchar_t *cmdline, const wchar_t *cwd) {
    wchar_t *buf = _wcsdup(cmdline);
    if (!buf) return -1;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    memset(&pi, 0, sizeof(pi));
    if (!CreateProcessW(NULL, buf, NULL, NULL, FALSE, CREATE_NEW_CONSOLE,
                        NULL, cwd, &si, &pi)) {
        free(buf);
        return -1;
    }
    free(buf);
    if (g_job) AssignProcessToJobObject(g_job, pi.hProcess);
    DWORD code = -1;
    if (WaitForSingleObject(pi.hProcess, INFINITE) == WAIT_OBJECT_0) {
        GetExitCodeProcess(pi.hProcess, &code);
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}

/* Zeigt die letzten Zeilen aus var\console.log bei unerwartetem Absturz. */
static void show_error_box_from_log(const wchar_t *log_path, int exit_code) {
    wchar_t tail_w[1400];
    tail_w[0] = 0;
    FILE *f = _wfopen(log_path, L"rb");
    if (f) {
        if (fseek(f, 0, SEEK_END) == 0) {
            long sz = ftell(f);
            long start = (sz > 1200) ? (sz - 1200) : 0;
            fseek(f, start, SEEK_SET);
            char buf[1201];
            size_t n = fread(buf, 1, sizeof(buf) - 1, f);
            buf[n] = 0;
            char *p = buf;
            if (start > 0) {
                char *nl = strchr(p, '\n');
                if (nl) p = nl + 1;
            }
            /* Auf die letzten 15 Zeilen begrenzen. */
            int lines = 0;
            char *scan = buf + n;
            while (scan > p) {
                scan--;
                if (*scan == '\n') {
                    lines++;
                    if (lines > 15) {
                        p = scan + 1;
                        break;
                    }
                }
            }
            MultiByteToWideChar(CP_UTF8, 0, p, -1, tail_w,
                                (int)(sizeof(tail_w) / sizeof(tail_w[0])));
            tail_w[(sizeof(tail_w) / sizeof(tail_w[0])) - 1] = 0;
        }
        fclose(f);
    }

    wchar_t msg[2200];
    if (tail_w[0]) {
        _snwprintf(msg, sizeof(msg) / sizeof(msg[0]),
                   L"gnos-ng stopped with an error (exit code %d).\n\n"
                   L"Log: %ls\n\n%ls",
                   exit_code, log_path, tail_w);
    } else {
        _snwprintf(msg, sizeof(msg) / sizeof(msg[0]),
                   L"gnos-ng stopped with an error (exit code %d).\n\n"
                   L"Log: %ls",
                   exit_code, log_path);
    }
    msg[(sizeof(msg) / sizeof(msg[0])) - 1] = 0;
    MessageBoxW(NULL, msg, APP_TITLE, MB_ICONERROR | MB_SETFOREGROUND);
}

/* Arbeitsverzeichnis fuer den Browser ausserhalb des Programmordners waehlen,
 * damit ein offener Browser kein Update-Umbenennen blockiert. */
static void get_browser_cwd(wchar_t *out, size_t count) {
    const wchar_t *up = _wgetenv(L"USERPROFILE");
    if (up && *up) {
        _snwprintf(out, count, L"%ls", up);
        out[count - 1] = 0;
        return;
    }
    const wchar_t *sr = _wgetenv(L"SystemRoot");
    if (sr && *sr) {
        _snwprintf(out, count, L"%ls", sr);
        out[count - 1] = 0;
        return;
    }
    out[0] = 0;
}

static int open_web_for_running(const wchar_t *cfg, int require_enabled) {
    char val[64];
    /* Im Hintergrundbetrieb laeuft die Weboberflaeche immer; nur neben einer
     * sichtbaren Konsole (--terminal) entscheidet [web] enabled. */
    if (require_enabled &&
        (!ini_get(cfg, "web", "enabled", val, sizeof(val)) || !is_ini_true(val))) {
        return 0;
    }
    int use_https = 1;
    if (ini_get(cfg, "web", "https", val, sizeof(val)) && is_ini_false(val)) {
        use_https = 0;
    }
    int port = 8780;
    if (ini_get(cfg, "web", "port", val, sizeof(val))) {
        int p = atoi(val);
        if (p >= 1 && p <= 65535) port = p;
    }

    /* Falls gnos gerade erst startet, bis zu 60 s auf den Web-Port warten. */
    ULONGLONG deadline = GetTickCount64() + 60000ULL;
    while (!port_open((unsigned short)port) && GetTickCount64() < deadline) {
        Sleep(250);
    }

    wchar_t url[128];
    _snwprintf(url, 128, L"%ls://127.0.0.1:%d/",
               use_https ? L"https" : L"http", port);
    url[127] = 0;

    wchar_t browser_dir[MAX_PATH];
    get_browser_cwd(browser_dir, MAX_PATH);
    AllowSetForegroundWindow(ASFW_ANY);
    ShellExecuteW(NULL, L"open", url, NULL,
                  browser_dir[0] ? browser_dir : NULL, SW_SHOWNORMAL);
    return 1;
}

int main(void) {
    _wputenv_s(L"PYTHONUTF8", L"1");
    _wputenv_s(L"PYTHONIOENCODING", L"utf-8");

    wchar_t dir[MAX_PATH];
    get_dir(dir, MAX_PATH);
    if (!dir[0]) {
        MessageBoxW(NULL, L"Cannot determine the program folder.",
                    APP_TITLE, MB_ICONERROR);
        return 1;
    }
    SetCurrentDirectoryW(dir);
    SetConsoleCtrlHandler(on_console, TRUE);

    wchar_t cfg[MAX_PATH], py[MAX_PATH], mercury[MAX_PATH], mercury_ini[MAX_PATH];
    wchar_t setup[MAX_PATH];
    join(cfg, MAX_PATH, dir, L"etc\\gnos.ini");
    join(py, MAX_PATH, dir, L"python\\python.exe");
    int have_mercury = find_mercury(dir, mercury, MAX_PATH);
    join(mercury_ini, MAX_PATH, dir, L"etc\\mercury.ini");
    join(setup, MAX_PATH, dir, L"Setup.exe");

    const wchar_t *raw_extra = extra_args();
    wchar_t extra_buf[4096];
    wchar_t tmp_buf[4096];
    int terminal_mode = strip_flag(raw_extra, L"--terminal", tmp_buf, 4096);
    strip_flag(tmp_buf, L"--background", extra_buf, 4096);
    const wchar_t *extra = extra_buf;

    /* "gnos-ng.exe --modem ax25|mercury" (und --terminal) ist ein normaler
     * Start mit etc\gnos.ini; alle anderen Parameter gehen wie bisher an
     * Python (Diagnose/Updater) mit sichtbarer bzw. umgeleiteter Konsole. */
    int force = forced_modem(extra);
    int start_with_modem = force && !wcsstr(extra, L"--config");
    if (extra && *extra && !start_with_modem && !terminal_mode) {
        ensure_console_for_cli();
        wchar_t cmd[3 * MAX_PATH + 4096];
        _snwprintf(cmd, sizeof(cmd) / sizeof(cmd[0]),
                   L"\"%ls\" -m gnos_ng %ls", py, extra);
        cmd[(sizeof(cmd) / sizeof(cmd[0])) - 1] = 0;
        return run_wait(cmd, dir, 0);
    }

    if (!file_exists(py)) {
        MessageBoxW(NULL,
                    L"python\\python.exe is missing.\n\n"
                    L"Please extract the package completely.",
                    APP_TITLE, MB_ICONERROR);
        return 1;
    }

    if (!file_exists(cfg)) {
        if (!file_exists(setup)) {
            MessageBoxW(NULL,
                        L"Please run Setup.exe first.",
                        APP_TITLE, MB_ICONINFORMATION);
            return 1;
        }
        int rc = run_wait(L"\"Setup.exe\" --from-launcher", dir, 0);
        if (rc != 0 || !file_exists(cfg)) {
            MessageBoxW(NULL,
                        L"The setup was not completed.",
                        APP_TITLE, MB_ICONWARNING);
            return 1;
        }
    }

    /* Der Starter, der gnos betreibt, haelt fuer seine ganze Laufzeit einen
     * benannten Mutex je Programmordner.  CreateMutexW ist atomar, damit
     * gewinnt auch bei schnellen Doppelklicks genau einer.  Andere Starter
     * duerfen nicht ueber die Prozessliste zaehlen: sonst haelt jeder den
     * anderen fuer das laufende gnos und keiner startet es. */
    wchar_t mutex_name[128];
    build_mutex_name(dir, mutex_name, 128);
    HANDLE hRun = CreateMutexW(NULL, FALSE, mutex_name);
    int other_owner = (hRun && GetLastError() == ERROR_ALREADY_EXISTS);

    /* Laeuft gnos bereits, nichts beenden und nichts neu starten: im
     * --terminal-Modus sichtbare Konsole nach vorn holen, im Hintergrundbetrieb
     * nur den Browser mit der gnos-Adresse oeffnen.  Das python.exe dieser
     * Installation zaehlt auch ohne Mutex (aelterer Starter). */
    DWORD pid_launcher = 0, pid_python = 0;
    find_running_launcher(dir, GetCurrentProcessId(), &pid_launcher, &pid_python);
    if (other_owner || pid_python) {
        if (hRun) {
            CloseHandle(hRun);
            hRun = NULL;
        }
        int shown_console = 0;
        DWORD pids[2] = { pid_launcher, pid_python };
        FreeConsole();
        for (int i = 0; i < 2; i++) {
            if (!pids[i]) continue;
            if (AttachConsole(pids[i])) {
                HWND con = GetConsoleWindow();
                if (con && IsWindowVisible(con)) {
                    ShowWindow(con, SW_RESTORE);
                    ShowWindow(con, SW_SHOW);
                    SetForegroundWindow(con);
                    shown_console = 1;
                }
                FreeConsole();
                if (shown_console) break;
            }
        }
        int web_opened = open_web_for_running(cfg, shown_console);
        if (!web_opened && !shown_console) {
            MessageBoxW(NULL, L"gnos-ng is already running.",
                        APP_TITLE, MB_ICONINFORMATION);
        }
        return 0;
    }

    _wputenv_s(L"GNOS_LAUNCHER", L"1");
    const wchar_t *no_browser = _wgetenv(L"GNOS_NO_BROWSER");
    if (!no_browser || !*no_browser) {
        _wputenv_s(L"GNOS_OPEN_BROWSER", L"1");
    } else {
        _wputenv_s(L"GNOS_OPEN_BROWSER", L"");
    }

    int rc = 0;
    for (;;) {
        {
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION jeli;
            memset(&jeli, 0, sizeof(jeli));
            /* BREAKAWAY_OK: der Update-Waechter (Selbst-Update ab 0.42.0) und der
               Browser starten mit CREATE_BREAKAWAY_FROM_JOB und ueberleben so das
               Ende dieses Starters; alle anderen Kinder bleiben im Job. */
            jeli.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE |
                                                    JOB_OBJECT_LIMIT_BREAKAWAY_OK;
            g_job = CreateJobObjectW(NULL, NULL);
            if (g_job) {
                SetInformationJobObject(g_job, JobObjectExtendedLimitInformation,
                                        &jeli, sizeof(jeli));
            }
        }

        PROCESS_INFORMATION mercury_pi;
        int started_mercury = 0;
        memset(&mercury_pi, 0, sizeof(mercury_pi));

        for (int i = 0; i < 20 && port_open(8300); i++) Sleep(150);

        if (force != 1 && port_open(8300)) {
            if (hRun) {
                CloseHandle(hRun);
                hRun = NULL;
            }
            if (g_job) {
                CloseHandle(g_job);
                g_job = NULL;
            }
            MessageBoxW(NULL,
                        L"Port 8300 is still in use -- a Mercury outside this "
                        L"installation is running there.\n\n"
                        L"Please stop that program or free the port.",
                        APP_TITLE, MB_ICONWARNING);
            return 1;
        }

        int meshonly = mesh_only(cfg);
        if (meshonly) {
            /* nur MeshCom: kein Mercury */
        } else if (force == 1) {
            /* --modem ax25: Betrieb nur ueber Direwolf, kein Mercury */
        } else if (!port_open(8300) && have_mercury && file_exists(mercury_ini)) {
            wchar_t mcmd[2 * MAX_PATH + 64];
            _snwprintf(mcmd, sizeof(mcmd) / sizeof(mcmd[0]),
                       L"\"%ls\" -C \"%ls\"", mercury, mercury_ini);
            mcmd[(sizeof(mcmd) / sizeof(mcmd[0])) - 1] = 0;
            if (spawn(mcmd, dir, 1, &mercury_pi) != 0) {
                /* Start fehlgeschlagen: trotzdem gnos-ng versuchen. */
                memset(&mercury_pi, 0, sizeof(mercury_pi));
            } else {
                started_mercury = 1;
            }
        } else if (!port_open(8300) && !have_mercury) {
            wchar_t msg[2 * MAX_PATH + 512];
            _snwprintf(msg, sizeof(msg) / sizeof(msg[0]),
                       L"mercury.exe was not found.\n\n"
                       L"Searched in:\n  %ls\\mercury\\mercury.exe\n"
                       L"  %ls\\mercury\\*\\mercury.exe\n\n"
                       L"Run Setup.exe to install Mercury, or put Mercury "
                       L"into the folder mercury\\.\n\n"
                       L"gnos-ng starts anyway; without Mercury the "
                       L"connection on port 8300 stays down.",
                       dir, dir);
            msg[(sizeof(msg) / sizeof(msg[0])) - 1] = 0;
            MessageBoxW(NULL, msg, APP_TITLE, MB_ICONWARNING);
        } else if (!port_open(8300) && !file_exists(mercury_ini)) {
            MessageBoxW(NULL,
                        L"etc\\mercury.ini is missing.\n\n"
                        L"Please run Setup.exe first. gnos-ng starts "
                        L"anyway, but cannot connect on port 8300 "
                        L"without a Mercury configuration.",
                        APP_TITLE, MB_ICONWARNING);
        }

        if (started_mercury) {
            for (int i = 0; i < 40; i++) {
                if (port_open(8300)) break;
                Sleep(500);
            }
        }

        wchar_t cmd[3 * MAX_PATH + 4096];
        if (terminal_mode) {
            _snwprintf(cmd, sizeof(cmd) / sizeof(cmd[0]),
                       L"\"%ls\" -m gnos_ng --config \"%ls\" --ui textual --terminal%ls%ls",
                       py, cfg, (extra && *extra) ? L" " : L"",
                       (extra && *extra) ? extra : L"");
        } else {
            _snwprintf(cmd, sizeof(cmd) / sizeof(cmd[0]),
                       L"\"%ls\" -m gnos_ng --config \"%ls\" --background%ls%ls",
                       py, cfg, start_with_modem ? L" " : L"",
                       start_with_modem ? extra : L"");
        }
        cmd[(sizeof(cmd) / sizeof(cmd[0])) - 1] = 0;

        /* Browser von python darf nach vorn kommen. */
        AllowSetForegroundWindow(ASFW_ANY);

        wchar_t log_path[MAX_PATH];
        log_path[0] = 0;
        if (terminal_mode) {
            rc = run_wait_terminal(cmd, dir);
        } else {
            HANDLE hLog = open_console_log(dir, log_path, MAX_PATH);
            rc = run_wait_bg(cmd, dir, hLog);
            if (hLog != INVALID_HANDLE_VALUE) CloseHandle(hLog);
        }

        if (g_job) {
            TerminateJobObject(g_job, 0);
        }
        if (started_mercury) {
            TerminateProcess(mercury_pi.hProcess, 0);
            if (WaitForSingleObject(mercury_pi.hProcess, 3000) != WAIT_OBJECT_0) {
                rc = -1;
            }
            CloseHandle(mercury_pi.hThread);
            CloseHandle(mercury_pi.hProcess);
        }
        if (g_job) {
            CloseHandle(g_job);
            g_job = NULL;
        }

        if (rc == 75) {
            /* Neustart durch python angefordert: ohne Browser erneut starten. */
            _wputenv_s(L"GNOS_NO_BROWSER", L"1");
            _wputenv_s(L"GNOS_OPEN_BROWSER", L"");
            _wputenv_s(L"GNOS_UPDATE_TRIAL", L"");
            Sleep(300);
            continue;
        }
        /* Vor einem Fehlerfenster den Mutex freigeben, damit ein neuer Klick
         * gnos starten kann.  Im Probelauf nach einem Update kein Fenster:
         * der Waechter soll das Ende sofort sehen und zurueckspringen. */
        if (hRun) {
            CloseHandle(hRun);
            hRun = NULL;
        }
        const wchar_t *trial = _wgetenv(L"GNOS_UPDATE_TRIAL");
        /* 76: Web-Stopp angefordert, Aufraeumen musste abgebrochen werden. */
        if (rc != 0 && rc != 76 && !terminal_mode && log_path[0] && !(trial && *trial)) {
            show_error_box_from_log(log_path, rc);
        }
        break;
    }
    return rc;
}
