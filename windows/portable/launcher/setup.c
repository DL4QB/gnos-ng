/*
 * Setup.exe fuer das portable gnos-ng-Paket (Windows, x86_64).
 *
 * Windows-GUI-Programm (Subsystem "windows"): es erscheint KEIN
 * Konsolenfenster.
 *
 * - entfernt Mark-of-the-Web (Zone.Identifier) rekursiv aus dem Paket
 * - startet den grafischen Assistenten windows\setup-gui.ps1 ueber
 *   PowerShell ohne Fenster (CREATE_NO_WINDOW, ExecutionPolicy Bypass)
 * - "Setup.exe --console" startet stattdessen die Konsolenfassung
 *   windows\setup.ps1 in einem sichtbaren Fenster (Diagnose)
 * - "Setup.exe --from-launcher" (Aufruf durch gnos-ng.exe beim Erststart):
 *   der Assistent bietet dann nicht an, gnos-ng selbst zu starten
 * - zeigt bei Fehlern eine MessageBox
 */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define APP_TITLE L"gnos-ng Setup"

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

static void join(wchar_t *out, size_t count, const wchar_t *dir, const wchar_t *rel) {
    _snwprintf(out, count, L"%ls\\%ls", dir, rel);
    out[count - 1] = 0;
}

static void unblock_tree(const wchar_t *dir) {
    wchar_t pattern[MAX_PATH];
    _snwprintf(pattern, MAX_PATH, L"%ls\\*", dir);
    pattern[MAX_PATH - 1] = 0;

    WIN32_FIND_DATAW fd;
    HANDLE h = FindFirstFileW(pattern, &fd);
    if (h == INVALID_HANDLE_VALUE) return;
    do {
        if (wcscmp(fd.cFileName, L".") == 0 ||
            wcscmp(fd.cFileName, L"..") == 0) {
            continue;
        }
        wchar_t path[MAX_PATH];
        _snwprintf(path, MAX_PATH, L"%ls\\%ls", dir, fd.cFileName);
        path[MAX_PATH - 1] = 0;
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            unblock_tree(path);
        } else {
            wchar_t ads[MAX_PATH + 32];
            _snwprintf(ads, MAX_PATH + 32, L"%ls:Zone.Identifier", path);
            ads[MAX_PATH + 31] = 0;
            DeleteFileW(ads);
        }
    } while (FindNextFileW(h, &fd));
    FindClose(h);
}

static int run_wait(const wchar_t *cmdline, const wchar_t *cwd, DWORD flags) {
    wchar_t *buf = _wcsdup(cmdline);
    if (!buf) return -1;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    memset(&pi, 0, sizeof(pi));
    if (!CreateProcessW(NULL, buf, NULL, NULL, FALSE, flags, NULL, cwd, &si, &pi)) {
        free(buf);
        return -1;
    }
    free(buf);
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 0;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}

static int has_arg(const wchar_t *name) {
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    int found = 0;
    if (argv) {
        for (int i = 1; i < argc; i++) {
            if (_wcsicmp(argv[i], name) == 0) found = 1;
        }
        LocalFree(argv);
    }
    return found;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show) {
    (void)inst; (void)prev; (void)cmdline; (void)show;

    wchar_t dir[MAX_PATH];
    get_dir(dir, MAX_PATH);
    if (!dir[0]) {
        MessageBoxW(NULL, L"Cannot determine the program folder.",
                    APP_TITLE, MB_ICONERROR);
        return 1;
    }
    SetCurrentDirectoryW(dir);

    int console = has_arg(L"--console");
    int from_launcher = has_arg(L"--from-launcher");

    wchar_t script[MAX_PATH];
    join(script, MAX_PATH, dir,
         console ? L"windows\\setup.ps1" : L"windows\\setup-gui.ps1");
    if (!file_exists(script)) {
        wchar_t msg[MAX_PATH + 128];
        _snwprintf(msg, sizeof(msg) / sizeof(msg[0]),
                   L"%ls is missing.\n\nPlease extract the package completely.",
                   script);
        msg[(sizeof(msg) / sizeof(msg[0])) - 1] = 0;
        MessageBoxW(NULL, msg, APP_TITLE, MB_ICONERROR);
        return 1;
    }

    unblock_tree(dir);

    wchar_t cmd[2 * MAX_PATH + 160];
    if (console) {
        _snwprintf(cmd, sizeof(cmd) / sizeof(cmd[0]),
                   L"powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"%ls\"",
                   script);
    } else {
        _snwprintf(cmd, sizeof(cmd) / sizeof(cmd[0]),
                   L"powershell.exe -NoProfile -STA -ExecutionPolicy Bypass "
                   L"-WindowStyle Hidden -File \"%ls\"%ls",
                   script, from_launcher ? L" -FromLauncher" : L"");
    }
    cmd[(sizeof(cmd) / sizeof(cmd[0])) - 1] = 0;

    /* Konsolenfassung: eigenes sichtbares Fenster.  GUI: gar keins. */
    int rc = run_wait(cmd, dir, console ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW);
    if (rc < 0) {
        MessageBoxW(NULL,
                    L"Windows PowerShell could not be started.\n\n"
                    L"Please repair Windows PowerShell 5.1.",
                    APP_TITLE, MB_ICONERROR);
        return 1;
    }
    if (rc != 0 && console) {
        MessageBoxW(NULL,
                    L"The setup ended with an error.\n\n"
                    L"Please check the output in the console window.",
                    APP_TITLE, MB_ICONWARNING);
    }
    /* Fehler im Assistenten meldet dieser selbst (Dialog und var\setup.log). */
    return rc;
}
